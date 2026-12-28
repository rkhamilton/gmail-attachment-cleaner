"""The parts of the app that a run uses, on a fake mailbox, for the tests that run the queue."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.browse import Index, ListRequest
from gmail_attachment_cleaner.database import Cleaned
from gmail_attachment_cleaner.gmail import API, Gmail, Request
from gmail_attachment_cleaner.marks import Marks
from gmail_attachment_cleaner.reader import GmailReader, PauseFile
from gmail_attachment_cleaner.runner import RunEnded, Runner
from gmail_attachment_cleaner.scan import Scanner, Turns, add_messages

from .conftest import wait_for
from .fakes import ADDRESS, FakeGmail, Stored


class App:
    """One mailbox and database, shared across restarts."""

    def __init__(self, engine, folder, messages, contents=None, indexed=False):
        self.engine = engine
        self.folder = folder
        self.mail = FakeGmail(messages)
        self.mail.contents = contents or {}
        self.before = {i: (set(m.labels), m.thread_id, m.date) for i, m in self.mail.stored.items()}
        self.mail.on_request = lambda name, request: self.check_nothing_is_lost()
        self.signed_out = 0
        self.lost: list[str] = []  # emails that at some moment had no good version outside Trash
        self.runner: Runner | None = None
        self.may_go: set[str] = set()  # those the test itself deletes for good
        if not indexed:
            add_messages(engine, [self.mail.listed(m) for m in messages])
        self.start()

    def start(self) -> None:
        self.marks = Marks(self.engine)
        self.gmail = Gmail(self.mail.send, lambda: "token", self.folder, limits=self.marks.limits)
        self.reader = GmailReader(self.mail.open, PauseFile(self.folder / "pause.json"))
        self.turns = Turns()
        self.scanner = Scanner(self.engine, self.reader, lambda: None, lambda: None, turns=self.turns)
        self.runner = Runner(
            self.engine, self.reader, self.gmail, self.marks, self.turns, on_sign_in_expired=self._expired
        )

    def _expired(self) -> None:
        self.signed_out += 1

    def gmail_request(self, method: str, path: str) -> Request:
        """A request from outside the app, as when the person uses Gmail."""
        return Request(method, API + path, "token", [], None, None)

    def restart(self) -> None:
        self.runner.close()
        self.reader.close()
        self.start()
        self.runner.open()

    def close(self) -> None:
        self.runner.close()
        self.reader.close()

    def run(self, *ids: str) -> None:
        self.marks.mark(list(ids), "remove")
        self.runner.run()

    def done(self) -> RunEnded:
        wait_for(lambda: self.runner.progress is None and self.runner.ended)
        return self.runner.ended

    def clean(self, *ids: str) -> RunEnded:
        self.run(*ids)
        return self.done()

    def downsize(self, *ids: str) -> RunEnded:
        self.marks.mark(list(ids), "downsize")
        self.runner.run()
        return self.done()

    def idle(self) -> None:
        """Wait until the background thread has nothing left to do, or has ended."""
        finished = []
        self.runner._add_job(lambda: finished.append(True))
        wait_for(lambda: finished or not self.runner._thread.is_alive())

    # What must always hold

    def copies(self, original: str) -> list[Stored]:
        """The good copies of an email outside Trash."""
        name = f"<{original}@example.com>".encode()
        return [m for m in self.mail.outside_trash().values() if m.raw and name in m.raw]

    def check_nothing_is_lost(self) -> None:
        for original in self.before:
            if original not in self.mail.outside_trash() and not self.copies(original):
                self.lost.append(original)  # the runner would catch an exception, so the fixture checks this

    def check_one_of_each(self) -> None:
        for original, (labels, thread, date) in self.before.items():
            kept = [m for m in self.mail.outside_trash().values() if m.id == original]
            kept += self.copies(original)
            assert len(kept) == 1, f"{original}: {len(kept)}"
            assert (kept[0].labels, kept[0].thread_id, kept[0].date) == (labels, thread, date)

    def states(self) -> dict[str, str]:
        with Session(self.engine) as session:
            return dict(session.execute(select(Cleaned.message_id, Cleaned.state).order_by(Cleaned.id)).all())

    def queue(self) -> list[str]:
        return Index(self.engine, ADDRESS).list(ListRequest(view="queue")).ids

    def rows(self, *ids: str):
        return Index(self.engine, ADDRESS, self.marks).rows(ids)
