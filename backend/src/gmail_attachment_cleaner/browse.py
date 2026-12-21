"""Answering the message list, its filters and search from the local index, with no Gmail request."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import (
    ColumnElement,
    Engine,
    and_,
    case,
    delete,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy.orm import Session, aliased, selectinload

from .database import Attachment, Kind, Message, MessageLabel, Recipient, Remembered, SavedView

type Who = Literal["others", "me"]
type SizeRange = Literal["over_25", "10_25", "5_10", "1_5", "under_1"]
type Sort = Literal["biggest", "newest", "oldest", "sender"]
type ThumbnailSize = Literal["small", "medium", "large"]

MB = 1_000_000  # as the interface shows sizes
SIZE_RANGES: dict[str, tuple[int, int | None]] = {
    "over_25": (25 * MB, None),
    "10_25": (10 * MB, 25 * MB),
    "5_10": (5 * MB, 10 * MB),
    "1_5": (1 * MB, 5 * MB),
    "under_1": (0, 1 * MB),
}
SENT, DRAFT = "\\Sent", "\\Draft"
# Gmail's own labels, as IMAP names them, as Gmail shows them, in the order of Gmail's sidebar.
SYSTEM_LABELS = {
    "\\Inbox": "Inbox",
    "\\Starred": "Starred",
    "\\Important": "Important",
    "\\Sent": "Sent",
    "\\Draft": "Drafts",
}
_SYSTEM_ORDER = {label: n for n, label in enumerate(SYSTEM_LABELS)}
PEOPLE_SHOWN = 10


class Period(BaseModel):
    """A stretch of the timeline: from the start of `start` to the end of `end`, each "2019" or "2019-03"."""

    start: str = Field(pattern=r"^\d{4}(-\d{2})?$")
    end: str = Field(pattern=r"^\d{4}(-\d{2})?$")


class Filters(BaseModel):
    who: list[Who] = []
    # Senders' addresses, or "@example.com" for everyone at a domain. With only "me" chosen in `who`,
    # these are the people the emails were sent to.
    people: list[str] = []
    period: Period | None = None
    kinds: list[Kind] = []
    sizes: list[SizeRange] = []
    labels: list[str] = []
    search: str = ""


class Person(BaseModel):
    name: str
    address: str


class Tile(BaseModel):
    id: int
    name: str
    content_type: str
    kind: Kind
    size: int
    thumbnail: Literal["ready", "none"] | None  # None until the app has tried to make one
    repeat: bool  # an earlier email in the conversation carries the same file


class Row(BaseModel):
    id: str
    thread_id: str
    date: datetime
    sender: Person
    from_me: bool
    draft: bool
    recipients: list[Person]  # the first few
    recipient_count: int
    subject: str
    size: int
    text_start: str | None  # None until fetched from Gmail
    attachments: list[Tile]


class ListRequest(BaseModel):
    filters: Filters = Filters()
    sort: Sort = "biggest"
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=0, le=500)


class Page(BaseModel):
    total: int
    total_size: int
    offset: int
    rows: list[Row]


class Count(BaseModel):
    value: str
    label: str
    messages: int
    size: int


class FacetsRequest(BaseModel):
    filters: Filters = Filters()
    people_by: Literal["people", "domains"] = "people"
    people_find: str = ""
    people_limit: int = Field(PEOPLE_SHOWN, ge=1, le=1000)
    year: str | None = Field(None, pattern=r"^\d{4}$")  # show this year's months on the timeline


class Facets(BaseModel):
    """What choosing each value in each filter panel would show, counting the other active filters."""

    who: list[Count]
    people: list[Count]
    more_people: bool
    sent_to: bool  # the people panel lists recipients, because only "Me" is chosen
    years: list[Count]
    months: list[Count]  # of `year`, if asked for
    kinds: list[Count]
    sizes: list[Count]
    labels: list[Count]


class NamedView(BaseModel):
    id: int
    name: str
    filters: Filters


class Place(BaseModel):
    """Where the person was, restored when the app opens."""

    filters: Filters = Filters()
    sort: Sort = "biggest"
    thumbnail_size: ThumbnailSize = "medium"
    first_row: int = 0  # the first email on screen, by position in the list
    year: str | None = None  # the year whose months the timeline shows


class Index:
    """Queries on one account's index."""

    def __init__(self, engine: Engine, account: str):
        self.engine = engine
        self.account = account.lower()

    # Building blocks

    def _from_me(self) -> ColumnElement[bool]:
        return or_(
            func.lower(Message.sender_address) == self.account,
            _has_label(SENT),
            _has_label(DRAFT),
        )

    def _conditions(self, filters: Filters, leave_out: str | None = None) -> list[ColumnElement[bool]]:
        """SQL conditions for the filters, without the one named in `leave_out`."""
        conditions = [_has(Attachment)]
        if leave_out != "who" and len(set(filters.who)) == 1:
            from_me = self._from_me()
            conditions.append(from_me if filters.who[0] == "me" else ~from_me)
        if leave_out != "people" and filters.people:
            conditions.append(self._people_condition(filters))
        if leave_out != "period" and filters.period:
            start, end = _period_bounds(filters.period)
            conditions += [Message.date >= start, Message.date < end]
        if leave_out != "kinds" and filters.kinds:
            conditions.append(_has(Attachment, Attachment.kind.in_(filters.kinds)))
        if leave_out != "sizes" and filters.sizes:
            conditions.append(or_(*(_size_condition(name) for name in filters.sizes)))
        if leave_out != "labels" and filters.labels:
            conditions.append(_has(MessageLabel, MessageLabel.label.in_(filters.labels)))
        if leave_out != "search":
            conditions += [_search_condition(word) for word in filters.search.split()]
        return conditions

    def _people_condition(self, filters: Filters) -> ColumnElement[bool]:
        addresses = [p.lower() for p in filters.people if not p.startswith("@")]
        domains = [p.lower() for p in filters.people if p.startswith("@")]

        def matches(column) -> ColumnElement[bool]:
            lowered = func.lower(column)
            return or_(
                lowered.in_(addresses) if addresses else false(),
                *(lowered.like(f"%{_escape(domain)}", escape="\\") for domain in domains),
            )

        if _sent_to(filters):
            return _has(Recipient, matches(Recipient.address))
        return matches(Message.sender_address)

    # The list

    def page(self, request: ListRequest) -> Page:
        conditions = self._conditions(request.filters)
        with Session(self.engine) as session:
            total, total_size = session.execute(
                select(func.count(), func.coalesce(func.sum(Message.size), 0)).where(*conditions)
            ).one()
            messages = session.scalars(
                select(Message)
                .where(*conditions)
                .order_by(*_order(request.sort))
                .offset(request.offset)
                .limit(request.limit)
                .options(
                    selectinload(Message.attachments),
                    selectinload(Message.recipients),
                    selectinload(Message.labels),
                )
            ).all()
            repeats = _repeats(session, [m.id for m in messages])
            rows = [self._row(m, repeats) for m in messages]
        return Page(total=total, total_size=total_size, offset=request.offset, rows=rows)

    def ids(self, filters: Filters, sort: Sort, offset: int, limit: int) -> list[str]:
        """The IDs of a stretch of the list, for fetching what it shows from Gmail."""
        if limit <= 0 or offset < 0:
            # SQLite reads a negative LIMIT as "no limit": never let a stretch become the whole list.
            raise ValueError(f"not a stretch of the list: offset {offset}, limit {limit}")
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(Message.id)
                    .where(*self._conditions(filters))
                    .order_by(*_order(sort))
                    .offset(offset)
                    .limit(limit)
                )
            )

    def _row(self, message: Message, repeats: set[int]) -> Row:
        labels = {label.label for label in message.labels}
        return Row(
            id=message.id,
            thread_id=message.thread_id,
            date=message.date,
            sender=Person(name=message.sender_name, address=message.sender_address),
            from_me=message.sender_address.lower() == self.account or bool(labels & {SENT, DRAFT}),
            draft=DRAFT in labels,
            recipients=[Person(name=r.name, address=r.address) for r in message.recipients[:3]],
            recipient_count=len(message.recipients),
            subject=message.subject,
            size=message.size,
            text_start=message.text_start,
            attachments=[
                Tile(
                    id=a.id,
                    name=a.name,
                    content_type=a.content_type,
                    kind=a.kind,
                    size=a.size,
                    thumbnail=a.thumbnail,
                    repeat=a.id in repeats,
                )
                for a in message.attachments
            ],
        )

    # The filter panels

    def facets(self, request: FacetsRequest) -> Facets:
        filters = request.filters
        with Session(self.engine) as session:

            def counts(column, leave_out: str, join=None, extra=()) -> list[tuple[str, int, int]]:
                """Messages and their size for each value of `column`, each message counted once."""
                inner = select(column.label("value"), Message.id.label("id"), Message.size.label("size"))
                inner = inner.select_from(Message)
                if join is not None:
                    inner = inner.join(*join)
                inner = inner.where(*self._conditions(filters, leave_out), *extra).distinct().subquery()
                return [
                    (value, n, size)
                    for value, n, size in session.execute(
                        select(inner.c.value, func.count(), func.sum(inner.c.size))
                        .group_by(inner.c.value)
                        .order_by(func.sum(inner.c.size).desc())
                    )
                ]

            who = {value: self._who_count(session, filters, value) for value in ("others", "me")}

            people, more = self._people_counts(session, request)

            local = func.datetime(Message.date, "localtime")
            years = sorted(counts(func.strftime("%Y", local), "period"))
            months = []
            if request.year:
                months = sorted(
                    counts(
                        func.strftime("%Y-%m", local),
                        "period",
                        extra=[func.strftime("%Y", local) == request.year],
                    )
                )

            kinds = {
                value: (n, size)
                for value, n, size in counts(
                    Attachment.kind, "kinds", (Attachment, Attachment.message_id == Message.id)
                )
            }
            bucket = case(
                *((_size_condition(name), literal(name)) for name in SIZE_RANGES),
            )
            sizes = {value: (n, size) for value, n, size in counts(bucket, "sizes")}
            labels = counts(
                MessageLabel.label, "labels", (MessageLabel, MessageLabel.message_id == Message.id)
            )

        return Facets(
            who=[_count(value, label, who) for value, label in (("others", "Others"), ("me", "Me"))],
            people=people,
            more_people=more,
            sent_to=_sent_to(filters),
            years=[Count(value=v, label=v, messages=n, size=s) for v, n, s in years],
            months=[Count(value=v, label=v, messages=n, size=s) for v, n, s in months],
            kinds=[
                _count(value, label, kinds)
                for value, label in (
                    ("picture", "Pictures"),
                    ("video", "Videos"),
                    ("document", "Documents"),
                    ("other", "Other"),
                )
            ],
            sizes=[
                _count(value, label, sizes)
                for value, label in (
                    ("over_25", "Over 25 MB"),
                    ("10_25", "10–25 MB"),
                    ("5_10", "5–10 MB"),
                    ("1_5", "1–5 MB"),
                    ("under_1", "Under 1 MB"),
                )
            ],
            labels=sorted(
                (Count(value=v, label=SYSTEM_LABELS.get(v, v), messages=n, size=s) for v, n, s in labels),
                key=lambda c: (_SYSTEM_ORDER.get(c.value, len(_SYSTEM_ORDER)), c.label.lower()),
            ),
        )

    def _who_count(self, session: Session, filters: Filters, value: str) -> tuple[int, int]:
        """What choosing only this value would show. Moving in or out of "Me" alone clears the people
        chosen, because they change from senders to recipients (as the interface does too)."""
        chosen = filters.model_copy(update={"who": [value]})
        if _sent_to(chosen) != _sent_to(filters):
            chosen = chosen.model_copy(update={"people": []})
        messages, size = session.execute(
            select(func.count(), func.coalesce(func.sum(Message.size), 0)).where(*self._conditions(chosen))
        ).one()
        return messages, size

    def _people_counts(self, session: Session, request: FacetsRequest) -> tuple[list[Count], bool]:
        filters = request.filters
        sent_to = _sent_to(filters)
        address = Recipient.address if sent_to else Message.sender_address
        name = Recipient.name if sent_to else Message.sender_name
        lowered = func.lower(address)
        domains = request.people_by == "domains"
        value = ("@" + func.substr(lowered, func.instr(lowered, "@") + 1)) if domains else lowered
        inner = select(
            value.label("value"),
            name.label("name"),
            Message.id.label("id"),
            Message.size.label("size"),
        ).select_from(Message)
        if sent_to:
            inner = inner.join(Recipient, Recipient.message_id == Message.id)
        find = [
            or_(name.like(f"%{_escape(word)}%", escape="\\"), lowered.like(f"%{_escape(word)}%", escape="\\"))
            for word in request.people_find.lower().split()
        ]
        inner = inner.where(*self._conditions(filters, "people"), *find).subquery()
        # Each message counted once per person, even if they are in To and Cc.
        per_message = (
            select(inner.c.value, func.max(inner.c.name).label("name"), inner.c.id, inner.c.size)
            .group_by(inner.c.value, inner.c.id)
            .subquery()
        )
        rows = session.execute(
            select(
                per_message.c.value,
                func.max(per_message.c.name),
                func.count(),
                func.sum(per_message.c.size),
            )
            .group_by(per_message.c.value)
            .order_by(func.sum(per_message.c.size).desc(), per_message.c.value)
            .limit(request.people_limit + 1)
        ).all()
        people = [
            Count(value=v, label=v if domains or not n else n, messages=c, size=s) for v, n, c, s in rows
        ]
        return people[: request.people_limit], len(people) > request.people_limit

    # Saved views

    def views(self) -> list[NamedView]:
        with Session(self.engine) as session:
            return [
                NamedView(id=v.id, name=v.name, filters=Filters.model_validate_json(v.filters))
                for v in session.scalars(select(SavedView).order_by(func.lower(SavedView.name)))
            ]

    def save_view(self, name: str, filters: Filters) -> NamedView:
        with Session(self.engine) as session:
            view = SavedView(name=name.strip(), filters=filters.model_dump_json())
            session.add(view)
            session.commit()
            return NamedView(id=view.id, name=view.name, filters=filters)

    def rename_view(self, view_id: int, name: str) -> None:
        with Session(self.engine) as session:
            if view := session.get(SavedView, view_id):
                view.name = name.strip()
                session.commit()

    def delete_view(self, view_id: int) -> None:
        with Session(self.engine) as session:
            session.execute(delete(SavedView).where(SavedView.id == view_id))
            session.commit()

    # Where the person was

    def place(self) -> Place:
        with Session(self.engine) as session:
            saved = session.get(Remembered, "place")
            return Place.model_validate_json(saved.value) if saved else Place()

    def save_place(self, place: Place) -> None:
        with Session(self.engine) as session:
            session.merge(Remembered(key="place", value=place.model_dump_json()))
            session.commit()


def _has(model, *conditions) -> ColumnElement[bool]:
    """The message has a row in `model` (its attachments, labels or recipients) meeting the conditions.

    Tied to the message alone, so it works in queries that also join `model`.
    """
    return (
        select(model.message_id)
        .where(model.message_id == Message.id, *conditions)
        .correlate(Message)
        .exists()
    )


def _has_label(label: str) -> ColumnElement[bool]:
    return _has(MessageLabel, MessageLabel.label == label)


def _sent_to(filters: Filters) -> bool:
    return set(filters.who) == {"me"}


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_condition(word: str) -> ColumnElement[bool]:
    pattern = f"%{_escape(word)}%"

    def like(column) -> ColumnElement[bool]:
        return column.like(pattern, escape="\\")

    return or_(
        like(Message.sender_name),
        like(Message.sender_address),
        like(Message.subject),
        _has(Recipient, or_(like(Recipient.name), like(Recipient.address))),
        _has(Attachment, like(Attachment.name)),
    )


def _size_condition(name: str) -> ColumnElement[bool]:
    low, high = SIZE_RANGES[name]
    return and_(Message.size >= low, Message.size < high if high is not None else true())


def _period_bounds(period: Period) -> tuple[datetime, datetime]:
    """The period's start and end as times, in this computer's time zone, the way the person sees dates."""

    def start_of(text: str) -> datetime:
        year, _, month = text.partition("-")
        return datetime(int(year), int(month or 1), 1).astimezone()

    def end_of(text: str) -> datetime:
        year, _, month = text.partition("-")
        if not month:
            return datetime(int(year) + 1, 1, 1).astimezone()
        y, m = (int(year), int(month) + 1) if int(month) < 12 else (int(year) + 1, 1)
        return datetime(y, m, 1).astimezone()

    first, last = sorted([period.start, period.end])
    return start_of(first), end_of(last)


def _order(sort: Sort) -> list:
    match sort:
        case "newest":
            return [Message.date.desc(), Message.id]
        case "oldest":
            return [Message.date, Message.id]
        case "sender":
            name = func.lower(func.coalesce(func.nullif(Message.sender_name, ""), Message.sender_address))
            return [name, Message.date.desc(), Message.id]
        case _:
            return [Message.size.desc(), Message.id]


def _repeats(session: Session, message_ids: list[str]) -> set[int]:
    """Attachments that an earlier email in the same conversation also carries (same name and size)."""
    if not message_ids:
        return set()
    earlier, earlier_attachment = aliased(Message), aliased(Attachment)
    return set(
        session.scalars(
            select(Attachment.id)
            .join(Message, Attachment.message_id == Message.id)
            .where(
                Message.id.in_(message_ids),
                exists().where(
                    earlier.thread_id == Message.thread_id,
                    earlier.date < Message.date,
                    earlier_attachment.message_id == earlier.id,
                    earlier_attachment.name == Attachment.name,
                    earlier_attachment.size == Attachment.size,
                    Attachment.name != "",
                ),
            )
        )
    )


def _count(value: str, label: str, found: dict[str, tuple[int, int]]) -> Count:
    messages, size = found.get(value, (0, 0))
    return Count(value=value, label=label, messages=messages, size=size)
