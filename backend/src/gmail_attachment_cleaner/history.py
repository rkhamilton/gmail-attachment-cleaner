"""What past runs did, from the record kept of every email cleaned."""

import json
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import Engine, case, func, select
from sqlalchemy.orm import Session

from .database import Cleaned, Run
from .marks import Reason
from .runner import IN_PROGRESS, KEPT_IN_TRASH, End, State

MOST_EMAILS = 100  # in one request
_FREED = Cleaned.size - Cleaned.copy_size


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
    in_trash: int  # emails whose originals are still in Trash, so they can be undone
    undone: int
    size: int  # bytes freed, or that will be, without what was undone
    waiting: int  # bytes of those that will be, once the originals leave Trash
    freed_by: datetime | None  # about when Gmail deletes the last of the originals still in Trash


class File(BaseModel):
    name: str
    size: int


class PastEmail(BaseModel):
    id: int
    state: State
    reason: Reason | None
    thread_id: str
    date: datetime
    sender_name: str
    sender_address: str
    subject: str
    files: list[File]
    size: int  # freed
    undo_until: datetime | None  # about when Gmail deletes the original, if it's in Trash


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
    with Session(engine) as session:
        found = session.execute(
            select(
                Run.id,
                Run.started_at,
                Run.ended,
                Run.finished_at,
                _count("cleaned", "freed", "undone", "restored"),
                _count("failed"),
                _count("cleaned"),
                _count("undone", "restored"),
                _size("cleaned", "freed"),
                _size("cleaned"),
                func.max(case((Cleaned.state == "cleaned", Cleaned.cleaned_at))),
            )
            .outerjoin(Cleaned, Cleaned.run_id == Run.id)
            .group_by(Run.id)
            .order_by(Run.id.desc())
        ).all()
    return [
        PastRun(
            id=run_id,
            started_at=started,
            ended=ended,
            seconds=seconds(started, finished, ended),
            cleaned=cleaned,
            failed=failed,
            in_trash=in_trash,
            undone=undone,
            size=size,
            waiting=waiting,
            freed_by=last and last + KEPT_IN_TRASH,
        )
        for run_id, started, ended, finished, cleaned, failed, in_trash, undone, size, waiting, last in found
    ]


def seconds(started: datetime, finished: datetime | None, ended: End | None) -> int | None:
    """How long a run took, if that's known: one cut short is only closed when the app next opens."""
    if finished is None or ended == "interrupted":
        return None
    return max(1, round((finished - started).total_seconds()))


def emails(engine: Engine, run_id: int, offset: int) -> PastEmails:
    """A run's emails, in the order they were cleaned, failures first."""
    with Session(engine) as session:
        found = session.scalars(
            select(Cleaned)
            .where(Cleaned.run_id == run_id, Cleaned.state.not_in(IN_PROGRESS))
            .order_by(Cleaned.state != "failed", Cleaned.id)
            .offset(offset)
            .limit(MOST_EMAILS + 1)
        ).all()
        return PastEmails(emails=[_email(row) for row in found[:MOST_EMAILS]], more=len(found) > MOST_EMAILS)


def _email(row: Cleaned) -> PastEmail:
    return PastEmail(
        id=row.id,
        state=row.state,
        reason=row.reason if row.state in ("failed", "cleaned", "freed") else None,
        thread_id=row.thread_id,
        date=row.date,
        sender_name=row.sender_name,
        sender_address=row.sender_address,
        subject=row.subject,
        files=[File(name=name, size=size) for name, size in json.loads(row.files)],
        size=row.size - row.copy_size if row.state != "failed" else 0,
        undo_until=row.cleaned_at + KEPT_IN_TRASH if row.state == "cleaned" else None,
    )
