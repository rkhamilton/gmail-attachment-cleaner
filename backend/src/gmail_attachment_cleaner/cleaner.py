"""The steps that clean one email, or undo that. Everything the app changes in Gmail is changed here.

The original goes to Trash only after its copy has been read back from Gmail and matches, and any files to
save are on the disk. Each step is written down before it is taken: see cleanings.py. Whatever interrupts it,
`carry_on` takes the email from the step it reached to the end.

Which email is next, and when to wait, stop, or try again, is up to runner.py.
"""

import contextlib
import hashlib
import imaplib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from pathlib import Path
from typing import NoReturn

from . import saving
from .cleanings import IN_PROGRESS, Cleanings, Moved
from .copies import MISPLACED, Copies, Failure, Job, NothingSmaller, differences, same_date
from .database import Cleaned
from .gmail import Gmail, Info, LimitReached, Refused, as_sent
from .google import NetworkError, SignInExpired
from .imap import Throttled
from .marks import Reason
from .options import DownsizeSettings, Options
from .plan import Work
from .reader import OpenFailed, Paused, ReaderClosed
from .rebuild import Built
from .repeats import Repeats
from .saving import DiskProblem
from .scan import Cancelled

log = logging.getLogger(__name__)

DISK = "disk"  # kept as the reason while the copy of an email whose files can't be saved is taken away

LOOK_AGAIN = 60  # seconds before deciding that a copy that isn't there was never added
SET_ASIDE_FOR = 60  # seconds before asking again which conversations are snoozed or muted
# The most units that each of these needs, from its first look at the two versions of an email to its last:
TRASH_ORIGINAL = 65  # looking at both, changing the copy, and trashing the original
TRASH_COPY = 80  # looking at both, trashing the copy, and looking at the original again
UNDO = 140  # the same, with two searches, two changes to the original, and a look at it after each
TRASH_AGAIN = 40  # looking at the copy, and trashing the original
LOOK = 20  # looking at one more email, which has the same files
LATELY = 10  # seconds for which what Gmail said about an email is taken as still true
ABOUT_A_COPY = 5000  # bytes, at most, sent with a copy to say where it goes
NOT_YET = timedelta(hours=1)  # Gmail may not show yet that an original trashed this recently is in Trash
FIXED_LABELS = {"SENT", "DRAFT", "TRASH", "SPAM", "CHAT"}  # Gmail doesn't let anyone change these


class Stopped(Exception):
    """The person pressed Stop while no email was half done in Gmail."""


class NotListed(Exception):
    """The email left the index since the run began, so nothing was done to it, and it keeps its mark."""


CLOSING = (Cancelled, ReaderClosed, SignInExpired)
UNREACHABLE = (NetworkError, OSError, imaplib.IMAP4.abort)
WAIT_FOR = (LimitReached, Paused, Throttled, OpenFailed, *UNREACHABLE)  # tried again later
PASS_ON = (Failure, DiskProblem, Moved, Stopped, *CLOSING, *WAIT_FOR)  # else it's one email's problem


class Cleaner:
    """Works on one email at a time. `wait` returns at the time it is given, or raises to end the work."""

    def __init__(self, gmail: Gmail, copies: Copies, cleanings: Cleanings, wait: Callable[[datetime], None]):
        self.gmail = gmail
        self.copies = copies
        self.cleanings = cleanings
        self.wait = wait
        self.repeats = Repeats(copies.engine, copies.reader, self._look)
        self._seen: dict[str, tuple[float, Info]] = {}  # what Gmail said lately, and when
        self._set_aside: tuple[float, set[str]] = (0.0, set())  # snoozed or muted conversations, and when

    def new_run(self) -> None:
        self._set_aside = (0.0, set())  # the person may have just unsnoozed one to clean it

    def new_try(self) -> None:
        self._seen.clear()

    # From the start, or from the step it reached

    def clean(self, run_id: int, options: Options, work: Work, upcoming: list[str]) -> None:
        """Clean an email. Raises Failure if it wasn't, or NotListed. The text of those `upcoming` is read
        along with it."""
        row = self.cleanings.new(run_id, work)
        if row is None:
            raise NotListed()  # which doesn't mean that it has left Gmail: a scan may have been cut off
        job = _job(row, options)
        # Started only if all of it fits, so that no email is left half done until the next day.
        there = as_sent(work.size) if work.whole and self.copies.has(work.id) else 0
        self.gmail.check_allowance(work.download - there, work.upload)
        try:
            info = self._look(work.id)
            if not _is_kept(info):
                self.cleanings.forget(work.id)  # deleted in Gmail meanwhile, so there is nothing to clean
                return
            if self._is_set_aside(info.thread_id):
                raise Failure("snoozed")
            if self.repeats.keepers(work.id) is None:
                raise Failure("last_copy")
            built = self._prepare(row, job, info, upcoming)
            # Pictures may come out bigger than expected. What was downloaded is kept for the next day.
            self.gmail.check_allowance(as_sent(len(built.raw)), len(built.raw) + ABOUT_A_COPY)
        except NothingSmaller as nothing:
            self.cleanings.add_unchanged(row, "kept", nothing.reason)
            return
        except Failure as failure:
            self.cleanings.add_unchanged(row, "failed", failure.reason)
            raise
        except PASS_ON:
            raise
        except Exception as error:
            log.exception("An email couldn't be prepared")
            reason = _reason(error)
            self.cleanings.add_unchanged(row, "failed", reason)
            raise Failure(reason) from None
        self.carry_on(self.cleanings.add(row), first=lambda row: self._add_copy(row, built))

    def undo(self, row_id: int) -> None:
        """Put an email back. Raises Failure if it wasn't."""
        row = self.cleanings.row(row_id)
        try:
            original = self._look(row.message_id)
        except PASS_ON:
            raise
        except Exception as error:
            log.exception("Couldn't find out where an original is")
            raise Failure(_reason(error)) from None
        # Written down now, because after an interruption nobody could tell who took it out of Trash.
        self.cleanings.advance(row, "taken_out" if _is_kept(original) else "undoing")
        self.carry_on(row_id)

    def carry_on(self, row_id: int, first: Callable[[Cleaned], None] | None = None) -> None:
        """Take an email from the step it reached to the end. Raises Failure if it wasn't cleaned."""
        steps = {
            "adding": self._find_copy,
            "added": self._check_copy,
            "checked": self._trash_original,
            "rejected": self._reject_copy,
            "undoing": self._undo,
            "taken_out": self._undo_taken_out,
        }
        while (row := self.cleanings.row(row_id)).state in steps:
            step, first = first or steps[row.state], None
            try:
                step(row)
            except Moved:
                log.warning("An email had moved on from the step the app was taking")
            except (Failure, NothingSmaller) as failure:
                row = self.cleanings.row(row_id)
                if row.state not in IN_PROGRESS:
                    raise
                self._give_up(row, failure.reason)
            except PASS_ON:
                raise
            except Exception as error:
                log.exception("A step failed with an email %s", row.state)
                self._give_up(self.cleanings.row(row_id), _reason(error))

    def _give_up(self, row: Cleaned, reason: Reason) -> None:
        """Bring an email whose step can't be done to a safe end, so that it never holds up the others."""
        match row.state:
            case "adding":
                # Its copy may be there all the same, and mustn't be left beside the original.
                found = []
                with contextlib.suppress(Refused):
                    found = self._copies_in_gmail(row)
                    for extra in found[1:]:
                        self.gmail.trash(extra)
                if found:
                    self.cleanings.advance(row, "rejected", copy_id=found[0], reason=reason)
                elif row.reason == "check":  # its second copy: the app has trashed the first
                    self._fail_if_kept(row, reason)
                else:
                    self._fail(row, reason)
            case "rejected":
                self._fail_if_kept(row, reason, unsure="check" if row.reason == "check" else reason)
            case "added" | "checked":
                self.cleanings.advance(row, "rejected", reason=reason)
            case "undoing" | "taken_out":
                self.cleanings.advance(row, "cleaned")
                raise Failure(reason)

    def _fail(self, row: Cleaned, reason: Reason) -> NoReturn:
        self.cleanings.fail(row, reason)
        raise Failure(reason)

    def _fail_if_kept(self, row: Cleaned, reason: Reason, unsure: Reason | None = None) -> NoReturn:
        """Failed, if the original is where it was. If Gmail won't say, or it is in Trash, the record must go
        on offering Undo, because the app may have moved it there itself. `look_in_trash` corrects that later
        if it wasn't needed."""
        with contextlib.suppress(Refused):
            if _is_kept(self.gmail.info(row.message_id)):
                self._fail(row, reason)
        self.cleanings.finish(row, in_trash=True, reason=unsure or reason)
        raise Failure(reason)

    # What Gmail says

    def _look(self, message_id: str) -> Info | None:
        """An email as Gmail has it now, or had it a few seconds ago."""
        when, info = self._seen.get(message_id, (0.0, None))
        if info and 0 <= time.time() - when < LATELY:
            return info
        info = self.gmail.info(message_id)
        if info:
            self._seen[message_id] = (time.time(), info)
        return info

    def _copy(self, row: Cleaned) -> Info | None:
        """An email's copy as Gmail has it now. None if it is gone, or if the ID that Gmail gave for it is
        some other email's, which isn't the app's to change."""
        return self.gmail.copy(row.copy_id, row.mark) if row.copy_id else None

    def _is_set_aside(self, thread_id: str) -> bool:
        """Whether the person snoozed or muted it. Replacing it would lose that, and a snoozed email would
        never come back to their Inbox."""
        when, threads = self._set_aside
        if not 0 <= time.time() - when < SET_ASIDE_FOR:
            threads = self.gmail.set_aside()
            self._set_aside = (time.time(), threads)
        return thread_id in threads

    def _copies_in_gmail(self, row: Cleaned) -> list[str]:
        return self.gmail.copies(row.mark, row.thread_id, row.message_id_header, row.date)

    # The copy

    def _prepare(self, row: Cleaned, job: Job, info: Info, upcoming: list[str]) -> Built:
        """Build the copy, save the files, and fill in what the record needs to add and find the copy."""
        if "DRAFT" in info.labels:
            raise Failure("draft")
        built = self.copies.build(job, upcoming)
        header = message_from_bytes(built.raw)
        if not same_date(header["Date"], info.date):
            raise Failure("date")
        row.thread_id, row.date = info.thread_id, info.date
        # The copy is added as read, because phones show a notification for a new unread email. Being unread
        # then counts as a change to the original since, which the copy is given before the original goes.
        row.labels = json.dumps(sorted(info.labels - {"UNREAD"}))
        row.copy_size = len(built.raw)
        row.files = json.dumps(
            [[f.name, f.size] if f.new_size is None else [f.name, f.size, f.new_size] for f in built.files]
        )
        # Text even if it has characters it shouldn't.
        row.message_id_header = str(header["Message-ID"]) if header["Message-ID"] else None
        if job.options.save:
            row.saved = self._save_files(row, job)
        return built

    def _job(self, row: Cleaned) -> Job:
        return _job(row, self.cleanings.options(row))

    def _save_files(self, row: Cleaned, job: Job) -> str:
        """Save what the copy won't have, or will have smaller. Returns the record of where it went."""
        sender, sent = row.sender_name or row.sender_address, "SENT" in json.loads(row.labels)
        saved = []
        for file in self.copies.originals(job):
            path = saving.save(job.options, sender, sent, row.date, file.name, file.data)
            saved.append([file.part, str(path), len(file.data), hashlib.sha256(file.data).hexdigest()])
        return json.dumps(saved)

    def _add_copy(self, row: Cleaned, built: Built) -> None:
        copy_id = self.gmail.insert(built.raw, json.loads(row.labels), row.thread_id)
        self.cleanings.advance(row, "added", copy_id=copy_id)

    def _find_copy(self, row: Cleaned) -> None:
        """It isn't known whether the copy was added, so look for it before adding it again."""
        found = self._copies_in_gmail(row)
        if not found:
            # A minute from now, not from when it was added: that try may itself have taken minutes.
            self.wait(datetime.now(UTC) + timedelta(seconds=LOOK_AGAIN))
            found = self._copies_in_gmail(row)
        if not found:
            original = self.gmail.info(row.message_id)
            if original and not _is_kept(original) and row.reason == "check":
                # The app has trashed the first copy, which was in the wrong conversation, and the person has
                # deleted the original since, so Undo is what brings the email back.
                self.cleanings.finish(row, in_trash=True, reason="check")
                return
            if not _is_kept(original):
                self._fail(row, "deleted")  # by the person, so there is nothing to add a copy of
            try:
                built = self.copies.build(self._job(row))
            except (Failure, NothingSmaller) as failure:
                self._fail(row, failure.reason)
            added = self.gmail.insert(built.raw, json.loads(row.labels), row.thread_id)
            found = [added, *(i for i in self._copies_in_gmail(row) if i != added)]
        # Before moving on, because only this step looks for more than one.
        for extra in found[1:]:
            log.warning("Gmail had a second copy of an email; moving it to Trash")
            self.gmail.trash(extra)
        self.cleanings.advance(row, "added", copy_id=found[0])

    def _check_copy(self, row: Cleaned) -> None:
        found = self.gmail.raw(row.copy_id, row.copy_size)
        if not found or found[0].in_trash:
            self.cleanings.advance(row, "rejected", reason="deleted")
            return
        self._seen[row.copy_id] = (time.time(), found[0])
        try:
            problems = differences(row, self.copies.build(self._job(row)), *found)
        except (Failure, NothingSmaller) as failure:
            problems = [failure.reason]  # the original can't be read any more, so nothing can be compared
        if problems:
            log.error("A copy didn't match its original: %s", ", ".join(problems))
            again = problems == [MISPLACED] and row.reason is None  # one more try, and only one
            self.cleanings.advance(row, "rejected", reason=MISPLACED if again else "check")
        else:
            self.cleanings.advance(row, "checked")

    # Before either version goes to Trash, the app makes sure the other is outside it. The app may have been
    # closed or paused for hours since the last step, and the person may have deleted one of the two. It must
    # be outside Spam too, because Gmail deletes what is in there after 30 days as well.

    def _wait_first(self, units: int) -> None:
        """Whatever trashes a version calls this before it looks at the two. From that look to the version
        going, nothing may wait, or the person could meanwhile delete the one that is to stay."""
        if self.gmail.wait_for_room(units):
            self._seen.clear()

    def _make_sure_of_original(self, row: Cleaned) -> None:
        """Look at the original once more after its copy went, before writing down an ending without Undo.

        Something may have held up the request that trashed the copy, such as a new sign-in or the computer
        going to sleep. If the original went meanwhile, the step is taken again, and finds both versions as
        they are now: a rejected copy then ends with Undo on offer, and an undo restores the original."""
        self._seen.clear()
        if not _is_kept(self._look(row.message_id)):
            raise Moved()

    def _trash_original(self, row: Cleaned) -> None:
        if self._is_set_aside(row.thread_id):  # while the app was closed, or just now
            self.cleanings.advance(row, "rejected", reason="snoozed")
            return
        keepers = self.repeats.keepers(row.message_id)  # the same
        if keepers is None:
            self.cleanings.advance(row, "rejected", reason="last_copy")
            return
        saved = json.loads(row.saved or "[]")
        if not all(saving.is_there(Path(path), *size_and_hash) for _, path, *size_and_hash in saved):
            try:
                row.saved = self._save_files(row, self._job(row))
            except DiskProblem:
                self.cleanings.advance(row, "rejected", reason=DISK)
                return
            self.cleanings.advance(row, "checked", saved=row.saved)
        self._wait_first(TRASH_ORIGINAL + LOOK * len(keepers))
        if not all(map(self.repeats.is_there, keepers)):
            raise Moved()  # so this step is taken again, and finds out whether another email has the files
        if not _is_kept(self._look(row.copy_id)):
            self.cleanings.advance(row, "rejected", reason="deleted")
            return
        original = self._look(row.message_id)
        if there := _outside_trash(original):
            before = set(json.loads(row.labels))
            added, removed = original.labels - before - FIXED_LABELS, before - original.labels - FIXED_LABELS
            if added or removed:  # it is unread, or the person filed it meanwhile
                labels = self.gmail.modify(row.copy_id, add=set(added), remove=set(removed))
                if labels is None or labels & {"TRASH", "SPAM"}:
                    self.cleanings.advance(row, "rejected", reason="deleted")
                    return
                row.labels = json.dumps(sorted(original.labels))
                self.cleanings.advance(row, "checked", labels=row.labels)
            in_trash = self.gmail.trash(row.message_id)
        else:
            in_trash = original is not None
        self.cleanings.finish(row, in_trash, just_now=there)

    def _reject_copy(self, row: Cleaned) -> None:
        self._wait_first(TRASH_COPY)
        copy = self._copy(row)
        original = self.gmail.info(row.message_id)
        if not _is_kept(original):
            if original is None and not _outside_trash(copy):
                self._fail(row, "deleted")  # both, by the person
            # The person deleted the original, so the copy is the one to keep. If that is in Trash too, they
            # can still undo.
            unsure = "check" if row.reason == "check" else None
            row.copy_id = copy and copy.id
            self.cleanings.finish(row, in_trash=original is not None, reason=unsure)
            return
        if _outside_trash(copy):
            self.gmail.trash(copy.id)
            self._make_sure_of_original(row)
        if row.reason == DISK:
            # Nothing is wrong with the email, so it stays in the queue, and the run ends.
            self.cleanings.remove(row)
            saving.check_room(self.cleanings.options(row), row.size)
            raise DiskProblem("folder_gone")
        if row.reason == MISPLACED:
            try:
                mark = secrets.token_hex(16)
                built = self.copies.build(replace(self._job(row), mark=mark))
            except (Failure, NothingSmaller) as failure:
                self._fail(row, failure.reason)
            # Marked "check" from here on, so that a second misplaced copy is a failure. Its own mark tells
            # the new copy from the old one.
            self.cleanings.advance(row, "adding", mark=mark, copy_id=None, reason="check")
            self._add_copy(self.cleanings.row(row.id), built)
            return
        self._fail(row, row.reason or "check")

    # Putting one back

    def _undo_taken_out(self, row: Cleaned) -> None:
        """The person may have filed the original since they took it out of Trash, so it stays as it is."""
        self._wait_first(TRASH_COPY)
        if not _is_kept(self._look(row.message_id)):
            self.cleanings.advance(row, "undoing")  # they put it back since, so this is like any other undo
            return
        copy = self._copy(row)
        if _outside_trash(copy):
            self.gmail.trash(copy.id)
        self._make_sure_of_original(row)
        self.cleanings.finish_undo(row)

    def _undo(self, row: Cleaned) -> None:
        self._wait_first(UNDO)
        original = self._look(row.message_id)
        if original is None:
            self.cleanings.advance(row, "freed")
            raise Failure("changed")
        # The person put it in Spam, so the app can't stand by it, and the copy stays. An original that the
        # app moved from Spam to Trash isn't in Spam any more, because Gmail takes that label off.
        if original.in_spam:
            self.cleanings.advance(row, "cleaned")
            raise Failure("changed")
        copy = self._copy(row)
        if _is_kept(copy):  # a copy in Spam has lost its Inbox label there, and the original must keep it
            labels = set(copy.labels)
            if self._is_set_aside(copy.thread_id):
                if original.in_trash:
                    self.cleanings.advance(row, "cleaned")
                    raise Failure("snoozed")
                labels.add("INBOX")  # it's half done, so finish, and bring it back now rather than never
            # The copy's labels are the latest: the person may have archived or filed it since. Written
            # down, because an interruption may come after the copy has gone.
            row.labels = json.dumps(sorted(labels))
            self.cleanings.advance(row, "undoing", labels=row.labels)
        wanted = set(json.loads(row.labels)) - FIXED_LABELS
        try:
            if original.in_trash:
                self.gmail.untrash(row.message_id)
                original = self.gmail.info(row.message_id)
            if original and (original.labels - FIXED_LABELS) != wanted:
                has = original.labels - FIXED_LABELS
                self.gmail.modify(row.message_id, add=wanted - has, remove=set(has - wanted))
                original = self.gmail.info(row.message_id)
        except Refused as refused:
            log.warning("Gmail wouldn't put an email back: %s", refused)
            original = self.gmail.info(row.message_id)
        if not _is_kept(original) or original.labels - FIXED_LABELS != wanted:
            if _outside_trash(copy) and _is_kept(original):
                self._trash_again(row)
            self.cleanings.advance(row, "cleaned")
            raise Failure("refused")
        if _outside_trash(copy):
            try:
                self.gmail.trash(row.copy_id)
            except Refused:
                if self._trash_again(row):
                    raise
            # Only after the copy went, which happens once. Otherwise an undo would never end if something
            # kept moving the original to Trash.
            self._make_sure_of_original(row)
        self.cleanings.finish_undo(row)

    def _trash_again(self, row: Cleaned) -> bool:
        """After an undo that failed, move the original back to Trash, rather than leave two of the email.
        False if the person has deleted the copy since the undo began, so the original is the one to keep."""
        self._wait_first(TRASH_AGAIN)
        if not _is_kept(self._copy(row)):
            return False
        self.gmail.trash(row.message_id)
        return True

    # Trash

    def look_in_trash(self, busy: Callable[[], bool]) -> bool:
        """Write down which originals have left Trash. Returns whether any have. Ends early once `busy`."""
        try:
            waiting = self.cleanings.in_trash()
            if not waiting:
                return False
            trashed = self.gmail.trashed()
            changed = False
            settled = datetime.now(UTC) - NOT_YET
            for row_id, message_id, cleaned_at in waiting:
                if message_id in trashed:
                    continue
                if busy():
                    break  # the person is waiting for something else; the next scan looks again
                info = self.gmail.info(message_id)
                if info is None:
                    self.cleanings.advance(self.cleanings.row(row_id), "freed")
                    changed = True
                elif _is_kept(info) and cleaned_at < settled:
                    self.cleanings.advance(self.cleanings.row(row_id), "restored")
                    changed = True
            return changed
        except (LimitReached, NetworkError, Refused, OSError) as problem:
            log.info("Couldn't look in Trash: %r", problem)
            return False


def _job(row: Cleaned, options: Options) -> Job:
    # Going by the action, so that an email to downsize is never taken for one whose files are removed.
    downsize = DownsizeSettings.model_validate_json(row.settings) if row.action == "downsize" else None
    return Job(row.message_id, row.mark, downsize, options)


def _reason(error: Exception) -> Reason:
    return "refused" if isinstance(error, Refused) else "unexpected"


def _outside_trash(info: Info | None) -> bool:
    return info is not None and not info.in_trash


def _is_kept(info: Info | None) -> bool:
    """Whether Gmail keeps this version of an email. It deletes what is in Spam after 30 days too, and a mail
    program's junk filter may take the copy of an old newsletter for new mail."""
    return _outside_trash(info) and not info.in_spam
