"""Answering the message list, its filters and search from the local index, with no Gmail request."""

from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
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

from .database import (
    DRAFT,
    SENT,
    Attachment,
    Cleaned,
    Decision,
    Kind,
    Message,
    MessageLabel,
    Recipient,
    Remembered,
    SavedView,
    ThumbnailState,
    among,
)
from .marks import QUEUED, Mark, Marks, Reason, Status, frees, is_signed, possible_marks
from .options import DownsizeSettings

type Who = Literal["others", "me"]
type SizeRange = Literal["over_25", "10_25", "5_10", "1_5", "under_1"]
type StatusFilter = Literal["unreviewed", "keep", "failed", "all"]
type Sort = Literal["biggest", "newest", "oldest", "sender"]
type ThumbnailSize = Literal["small", "large"]

MB = 1_000_000  # as the interface shows sizes
SIZE_RANGES: dict[str, tuple[int, int | None]] = {
    "over_25": (25 * MB, None),
    "10_25": (10 * MB, 25 * MB),
    "5_10": (5 * MB, 10 * MB),
    "1_5": (1 * MB, 5 * MB),
    "under_1": (0, 1 * MB),
}
# Gmail's own labels, as IMAP names them, as Gmail shows them, in the order of Gmail's sidebar.
SYSTEM_LABELS = {
    "\\Inbox": "Inbox",
    "\\Starred": "Starred",
    "\\Important": "Important",
    "\\Sent": "Sent",
    "\\Draft": "Drafts",
}
_SYSTEM_ORDER = {label: n for n, label in enumerate(SYSTEM_LABELS)}
PEOPLE_SHOWN = 5
MOST_ROWS = 200  # in one request


class Period(BaseModel):
    """A stretch of the timeline: from the start of `start` to the end of `end`, each "2019" or "2019-03"."""

    start: str = Field(pattern=r"^\d{4}(-\d{2})?$")
    end: str = Field(pattern=r"^\d{4}(-\d{2})?$")


class Filters(BaseModel):
    status: StatusFilter = "unreviewed"
    who: list[Who] = []
    # Senders' addresses, or "@example.com" for everyone at a domain. With only "me" chosen in `who`,
    # these are the people the emails were sent to.
    people: list[str] = []
    period: Period | None = None
    kinds: list[Kind] = []
    sizes: list[SizeRange] = []
    labels: list[str] = []
    repeated: bool = False  # only emails whose every file is in an earlier email of the conversation too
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
    thumbnail: ThumbnailState  # None until the app has tried to make one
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
    conversation: int  # how many other emails with attachments its conversation has
    status: Status
    shrinks: list[Literal["photo", "video"]]  # what Downsize would make smaller in it
    downsize: DownsizeSettings | None  # how small they become, if it's marked Downsize
    problem: Reason | None  # why the app couldn't clean it, if it failed: see marks.Reason
    cannot: Literal["draft", "signed", "running"] | None  # why its attachments can't be removed
    marks: list[Mark]  # the marks that can apply to it
    frees: int | None  # bytes that running the queue would free, if it is queued


class ListRequest(BaseModel):
    view: Literal["review", "queue"] = "review"  # the queue is never filtered
    filters: Filters = Filters()
    sort: Sort = "biggest"
    keep: list[str] = []  # emails to list whatever their status or the filters: those marked in this list


class EmailList(BaseModel):
    """Every email in a list, in order. The interface keeps it, so rows stay put while it is worked on."""

    ids: list[str]
    sizes: list[int]  # of each, in the same order


class RowsRequest(BaseModel):
    ids: list[str] = Field(max_length=MOST_ROWS)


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

    status: list[Count]
    who: list[Count]
    people: list[Count]
    more_people: bool
    # What has become of the emails that match, apart from their status, and are no longer to be decided on:
    queued: int
    cleaning: int  # by the run in progress
    cleaned: int  # emails from the people chosen that are cleaned already, so are listed nowhere here
    sent_to: bool  # the people panel lists recipients, because only "Me" is chosen
    years: list[Count]
    months: list[Count]  # of `year`, if asked for
    kinds: list[Count]
    sizes: list[Count]
    labels: list[Count]
    repeated: Count


class NamedView(BaseModel):
    id: int
    name: str
    filters: Filters


class Place(BaseModel):
    """Where the person was, restored when the app opens."""

    filters: Filters = Filters()
    sort: Sort = "biggest"
    thumbnail_size: ThumbnailSize = "small"
    first_email: str | None = None  # the first email on screen that is still in the list
    year: str | None = None  # the year whose months the timeline shows


class Index:
    """Queries on one account's index."""

    def __init__(self, engine: Engine, account: str, marks: Marks | None = None):
        self.engine = engine
        self.marks = marks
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
        if leave_out != "status" and filters.status != "all":
            conditions.append(filters.status == _STATUS)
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
        if filters.repeated:
            conditions.append(~_has(Attachment, ~_in_an_earlier_email(kept=True)))
        if leave_out != "search":
            conditions += [_search_condition(word) for word in filters.search.split()]
        return conditions

    def _people_condition(self, filters: Filters) -> ColumnElement[bool]:
        if _sent_to(filters):
            return _has(Recipient, _is_one_of(Recipient.address, filters.people))
        return _is_one_of(Message.sender_address, filters.people)

    def _running(self) -> ColumnElement[bool]:
        """A run has taken the email on, so it isn't work for the next one."""
        return among(Message.id, self.marks.running if self.marks else ())

    def _queued(self, session: Session, filters: Filters) -> tuple[int, int]:
        """How many emails that match the filters, whatever their status, are queued and being cleaned."""
        matching = (*self._conditions(filters, "status"), _STATUS.in_(QUEUED))
        queued, cleaning = (
            session.scalar(select(func.count()).select_from(Message).where(*matching, running))
            for running in (~self._running(), self._running())
        )
        return queued, cleaning

    def _cleaned(self, session: Session, filters: Filters) -> int:
        if not filters.people or _sent_to(filters):
            return 0
        return session.scalar(
            select(func.count())
            .select_from(Cleaned)
            .where(
                Cleaned.state.in_(("cleaned", "freed")), _is_one_of(Cleaned.sender_address, filters.people)
            )
        )

    # The list

    def list(self, request: ListRequest) -> EmailList:
        if request.view == "queue":
            conditions = [_has(Attachment), _STATUS.in_(QUEUED), ~self._running()]
        else:
            conditions = self._conditions(request.filters)
            if request.keep:
                conditions = [
                    _has(Attachment),
                    or_(and_(*conditions), among(Message.id, request.keep)),
                ]
        return self._emails(conditions, _order(request.sort))

    def conversation(self, thread_id: str) -> EmailList:
        """Every email with attachments in a conversation, oldest first."""
        return self._emails([_has(Attachment), Message.thread_id == thread_id], _order("oldest"))

    def _emails(self, conditions, order) -> EmailList:
        with Session(self.engine) as session:
            found = session.execute(
                select(Message.id, Message.size).where(*conditions).order_by(*order)
            ).all()
        return EmailList(ids=[message_id for message_id, _ in found], sizes=[size for _, size in found])

    def rows(self, ids: Sequence[str]) -> Sequence[Row]:
        """What the list shows for these emails, in the order asked for, without any no longer there."""
        with Session(self.engine) as session:
            messages = {
                m.id: m
                for m in session.scalars(
                    select(Message)
                    .where(Message.id.in_(ids))
                    .options(
                        selectinload(Message.attachments),
                        selectinload(Message.recipients),
                        selectinload(Message.labels),
                    )
                )
            }
            repeats = _repeats(session, ids)
            threads = {m.thread_id for m in messages.values()}
            conversations = dict(
                session.execute(
                    select(Message.thread_id, func.count())
                    .where(Message.thread_id.in_(threads), _has(Attachment))
                    .group_by(Message.thread_id)
                ).all()
            )
            decisions = {
                d.message_id: d for d in session.scalars(select(Decision).where(Decision.message_id.in_(ids)))
            }
            return [
                self._row(
                    m,
                    repeats,
                    max(0, conversations.get(m.thread_id, 0) - 1),
                    decisions.get(m.id),
                )
                for message_id in ids
                if (m := messages.get(message_id))
            ]

    def _row(self, message: Message, repeats: set[int], conversation: int, decision: Decision | None) -> Row:
        status: Status = decision.status if decision else "unreviewed"
        downsize = DownsizeSettings.model_validate_json(decision.settings) if status == "downsize" else None
        labels = {label.label for label in message.labels}
        draft = DRAFT in labels
        running = self.marks is not None and message.id in self.marks.running
        return Row(
            id=message.id,
            thread_id=message.thread_id,
            date=message.date,
            sender=Person(name=message.sender_name, address=message.sender_address),
            from_me=message.sender_address.lower() == self.account or bool(labels & {SENT, DRAFT}),
            draft=draft,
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
            conversation=conversation,
            status=status,
            shrinks=[
                *(["photo"] if any(a.photo for a in message.attachments) else []),
                *(["video"] if any(a.video for a in message.attachments) else []),
            ],
            downsize=downsize,
            problem=decision.reason if decision else None,
            cannot="running"
            if running
            else "draft"
            if draft
            else "signed"
            if is_signed(message.attachments)
            else None,
            marks=[] if running else possible_marks(draft, message.attachments),
            frees=frees(status, message.attachments, downsize),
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

            statuses = {value: (n, size) for value, n, size in counts(_STATUS, "status")}
            statuses["all"] = tuple(map(sum, zip((0, 0), *statuses.values(), strict=True)))
            who = {value: self._who_count(session, filters, value) for value in ("others", "me")}
            repeated = self._total(session, filters.model_copy(update={"repeated": True}))

            people, more = self._people_counts(session, request)
            queued, cleaning = self._queued(session, filters)
            cleaned = self._cleaned(session, filters)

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
            status=[
                _count(value, label, statuses)
                for value, label in (
                    ("unreviewed", "Undecided"),
                    ("keep", "Keeping"),
                    ("failed", "Couldn't be cleaned"),
                    ("all", "All"),
                )
            ],
            who=[
                _count(value, label, who) for value, label in (("others", "Received"), ("me", "Sent by you"))
            ],
            people=people,
            more_people=more,
            queued=queued,
            cleaning=cleaning,
            cleaned=cleaned,
            sent_to=_sent_to(filters),
            years=[Count(value=v, label=v, messages=n, size=s) for v, n, s in years],
            months=[Count(value=v, label=v, messages=n, size=s) for v, n, s in months],
            kinds=[
                _count(value, label, kinds)
                for value, label in (
                    ("picture", "Pictures"),
                    ("video", "Videos"),
                    ("document", "Documents"),
                    ("other", "Other files"),
                )
            ],
            sizes=[
                _count(value, label, sizes)
                for value, label in (
                    ("over_25", "Over 25 MB"),
                    ("10_25", "10 to 25 MB"),
                    ("5_10", "5 to 10 MB"),
                    ("1_5", "1 to 5 MB"),
                    ("under_1", "Under 1 MB"),
                )
            ],
            labels=sorted(
                (Count(value=v, label=SYSTEM_LABELS.get(v, v), messages=n, size=s) for v, n, s in labels),
                key=lambda c: (_SYSTEM_ORDER.get(c.value, len(_SYSTEM_ORDER)), c.label.lower()),
            ),
            repeated=_count("repeated", "Repeated files", {"repeated": repeated}),
        )

    def _who_count(self, session: Session, filters: Filters, value: str) -> tuple[int, int]:
        """What choosing only this value would show. Moving in or out of "Me" alone clears the people
        chosen, because they change from senders to recipients (as the interface does too)."""
        chosen = filters.model_copy(update={"who": [value]})
        if _sent_to(chosen) != _sent_to(filters):
            chosen = chosen.model_copy(update={"people": []})
        return self._total(session, chosen)

    def _total(self, session: Session, filters: Filters) -> tuple[int, int]:
        """How many emails match, and their size."""
        messages, size = session.execute(
            select(func.count(), func.coalesce(func.sum(Message.size), 0)).where(*self._conditions(filters))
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
        emails = select(
            value.label("value"),
            name.label("name"),
            Message.id.label("id"),
            Message.size.label("size"),
        ).select_from(Message)
        if sent_to:
            emails = emails.join(Recipient, Recipient.message_id == Message.id)

        def people(*conditions, limit: int | None = None) -> list[Count]:
            inner = emails.where(*self._conditions(filters, "people"), *conditions).subquery()
            # Each message counted once per person, even if they are in To and Cc.
            per_message = (
                select(inner.c.value, func.max(inner.c.name).label("name"), inner.c.id, inner.c.size)
                .group_by(inner.c.value, inner.c.id)
                .subquery()
            )
            size = func.sum(per_message.c.size)
            found = session.execute(
                select(per_message.c.value, func.max(per_message.c.name), func.count(), size)
                .group_by(per_message.c.value)
                .order_by(size.desc(), per_message.c.value)
                .limit(limit)
            )
            return [
                Count(value=v, label=v if domains or not n else n, messages=c, size=s) for v, n, c, s in found
            ]

        find = [
            or_(name.like(f"%{_escape(word)}%", escape="\\"), lowered.like(f"%{_escape(word)}%", escape="\\"))
            for word in request.people_find.lower().split()
        ]
        most = people(*find, limit=request.people_limit + 1)
        shown, more = most[: request.people_limit], len(most) > request.people_limit
        # Those chosen are always listed, whatever is being looked for, so that they can be seen and unchosen.
        chosen = {p.lower() for p in filters.people if p.startswith("@") == domains}
        missing = chosen - {count.value for count in shown}
        if missing:
            others = people(value.in_(missing))
            gone = sorted(missing - {count.value for count in others})
            shown += others
            shown += [Count(value=p, label=_name(session, p), messages=0, size=0) for p in gone]
        return shown, more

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
            try:
                return Place.model_validate_json(saved.value) if saved else Place()
            except ValidationError:  # saved by a version of the app with other choices
                return Place()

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


_STATUS = func.coalesce(
    select(Decision.status).where(Decision.message_id == Message.id).correlate(Message).scalar_subquery(),
    "unreviewed",
)


def _has_label(label: str) -> ColumnElement[bool]:
    return _has(MessageLabel, MessageLabel.label == label)


def _sent_to(filters: Filters) -> bool:
    return set(filters.who) == {"me"}


def _name(session: Session, address: str) -> str:
    """What to call someone none of whose emails are listed: they may all be cleaned."""
    for table in (Message, Cleaned):
        name = session.scalar(
            select(func.max(table.sender_name)).where(func.lower(table.sender_address) == address)
        )
        if name:
            return name
    return address


def _is_one_of(column, people: Sequence[str]) -> ColumnElement[bool]:
    """The address in `column` is one of these, or at one of these domains ("@example.com")."""
    lowered = func.lower(column)
    addresses = [p.lower() for p in people if not p.startswith("@")]
    domains = [p.lower() for p in people if p.startswith("@")]
    return or_(
        lowered.in_(addresses) if addresses else false(),
        *(lowered.like(f"%{_escape(domain)}", escape="\\") for domain in domains),
    )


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


def _repeats(session: Session, message_ids: Sequence[str]) -> set[int]:
    """Attachments that an earlier email in the same conversation also carries (same name and size)."""
    if not message_ids:
        return set()
    return set(
        session.scalars(
            select(Attachment.id)
            .join(Message, Attachment.message_id == Message.id)
            .where(Message.id.in_(message_ids), _in_an_earlier_email())
        )
    )


def _in_an_earlier_email(kept: bool = False) -> ColumnElement[bool]:
    """An earlier email of the conversation has the attachment too, by name and size.

    With `kept`, only one that will still have it: not a draft, and not in Ready to clean. So removing the
    files of every email this finds never removes the last copy of a file.
    """
    earlier, same = aliased(Message), aliased(Attachment)
    conditions = [
        earlier.thread_id == Message.thread_id,
        earlier.date < Message.date,
        same.message_id == earlier.id,
        same.name == Attachment.name,
        same.size == Attachment.size,
        Attachment.name != "",
    ]
    if kept:
        conditions += [
            earlier.id.not_in(select(Decision.message_id).where(Decision.status.in_(QUEUED))),
            earlier.id.not_in(select(MessageLabel.message_id).where(MessageLabel.label == DRAFT)),
        ]
    return exists().where(*conditions).correlate(Message, Attachment)


def _count(value: str, label: str, found: dict[str, tuple[int, int]]) -> Count:
    messages, size = found.get(value, (0, 0))
    return Count(value=value, label=label, messages=messages, size=size)
