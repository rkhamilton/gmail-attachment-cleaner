"""What past runs did, from the record kept of every email cleaned."""

import json
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import Engine, and_, case, func, select
from sqlalchemy.orm import Session

from .cleanings import CAN_UNDO, IN_PROGRESS, KEPT_IN_TRASH, State, changed_since
from .copies import Action
from .database import Cleaned, Run
from .marks import Reason
from .options import Options
from .runner import End

MOST_EMAILS = 100  # in one request
_FREED = Cleaned.size - Cleaned.copy_size
_UNCHANGED = ("failed", "skipped", "kept")


class Savings(BaseModel):
    freed: int  # bytes: the originals are gone
    in_trash: int  # bytes that will be freed once Trash is emptied
    emails: int
    runs: int


class PastRun(BaseModel):
    id: int
    started_at: datetime
    ended: End | None  # None while it's running
    seconds: int | None  # how long it took, unless it was cut short by the app closing
    cleaned: int  # emails, whatever happened to their originals since
    failed: int
    skipped: int  # left as they were on purpose: see marks.outcome
    kept: int  # left as they were, because none of their pictures came out smaller
    in_trash: int  # emails whose originals are still in Trash
    can_undo: int  # of those, the ones that weren't cleaned again since: the latest is undone first
    undone: int
    size: int  # bytes freed, or that will be, without what was undone
    waiting: int  # bytes of those that will be, once the originals leave Trash
    freed_by: datetime | None  # about when Gmail deletes the last of the originals still in Trash
    undo_until: datetime | None  # the last day on which all that can be undone still can
    saved_in: str | None  # the folder its files were saved in, if they were


class File(BaseModel):
    name: str
    size: int
    new_size: int | None  # None if it was removed


class PastEmail(BaseModel):
    id: int
    state: State
    action: Action
    reason: Reason | None
    thread_id: str
    date: datetime
    sender_name: str
    sender_address: str
    subject: str
    files: list[File]
    size: int  # freed
    undo_until: datetime | None  # the day before Gmail deletes the original, about, if it's in Trash
    cleaned_again: bool  # since, and that has to be undone before this
    saved: bool  # its files are on the computer


class PastEmails(BaseModel):
    emails: list[PastEmail]
    more: bool


def _count(*states: str):
    return func.count(case((Cleaned.state.in_(states), 1)))


def _size(*states: str):
    return func.coalesce(func.sum(case((Cleaned.state.in_(states), _FREED), else_=0)), 0)


def savings(engine: Engine) -> Savings:
    with Session(engine) as session:
        freed, in_trash, emails = session.execute(
            select(_size("freed"), _size("cleaned"), _count("freed", "cleaned"))
        ).one()
        runs = session.scalar(select(func.count()).select_from(Run))
    return Savings(freed=freed, in_trash=in_trash, emails=emails, runs=runs)


def runs(engine: Engine) -> list[PastRun]:
    """Every run, newest first."""
    undoable = and_(Cleaned.state == "cleaned", ~changed_since())
    counts = {
        "cleaned": _count("cleaned", "freed", "undone", "restored"),
        "failed": _count("failed"),
        "skipped": _count("skipped"),
        "kept": _count("kept"),
        "in_trash": _count("cleaned"),
        "can_undo": func.count(case((undoable, 1))),
        "undone": _count("undone", "restored"),
        "size": _size("cleaned", "freed"),
        "waiting": _size("cleaned"),
    }
    with Session(engine) as session:
        found = session.execute(
            select(
                Run,
                func.max(case((Cleaned.state == "cleaned", Cleaned.cleaned_at))),
                func.min(case((undoable, Cleaned.cleaned_at))),
                func.count(Cleaned.saved),
                *counts.values(),
            )
            .outerjoin(Cleaned, Cleaned.run_id == Run.id)
            .group_by(Run.id)
            .order_by(Run.id.desc())
        ).all()
    return [
        PastRun(
            id=run.id,
            started_at=run.started_at,
            ended=run.ended,
            seconds=seconds(run.started_at, run.finished_at, run.ended),
            freed_by=last and last + KEPT_IN_TRASH,
            undo_until=earliest and earliest + CAN_UNDO,
            saved_in=str(Options.model_validate_json(run.options).save_folder()) if saved else None,
            **dict(zip(counts, counted, strict=True)),
        )
        for run, last, earliest, saved, *counted in found
    ]


def seconds(started: datetime, finished: datetime | None, ended: End | None) -> int | None:
    """How long a run took, if that's known: one cut short is only closed when the app next opens."""
    if finished is None or ended == "interrupted":
        return None
    return max(1, round((finished - started).total_seconds()))


def emails(engine: Engine, run_id: int, offset: int) -> PastEmails:
    """A run's emails, in the order they were cleaned, after any that failed or were skipped."""
    with Session(engine) as session:
        found = session.execute(
            select(Cleaned, changed_since())
            .where(Cleaned.run_id == run_id, Cleaned.state.not_in(IN_PROGRESS))
            .order_by(Cleaned.state != "failed", Cleaned.state != "skipped", Cleaned.id)
            .offset(offset)
            .limit(MOST_EMAILS + 1)
        ).all()
        listed = [_email(row, again) for row, again in found[:MOST_EMAILS]]
        return PastEmails(emails=listed, more=len(found) > MOST_EMAILS)


def _email(row: Cleaned, cleaned_again: bool) -> PastEmail:
    return PastEmail(
        id=row.id,
        state=row.state,
        action=row.action,
        reason=row.reason if row.state in (*_UNCHANGED, "cleaned", "freed") else None,
        thread_id=row.thread_id,
        date=row.date,
        sender_name=row.sender_name,
        sender_address=row.sender_address,
        subject=row.subject,
        files=[
            File(name=name, size=size, new_size=new[0] if new else None)
            for name, size, *new in json.loads(row.files)
        ],
        size=row.size - row.copy_size if row.state not in _UNCHANGED else 0,
        undo_until=row.cleaned_at + CAN_UNDO if row.state == "cleaned" else None,
        cleaned_again=cleaned_again,
        saved=bool(row.saved),
    )
