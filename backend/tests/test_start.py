"""Only one copy of the app may work on the mailbox."""

import threading

from gmail_attachment_cleaner import start
from gmail_attachment_cleaner.storage import Storage, hold


def test_a_second_copy_waits_until_the_first_has_closed(tmp_path):
    storage = Storage(tmp_path)
    first = hold(storage.lock_file)
    assert start._only_copy(storage, longest=0) == (None, None)
    threading.Timer(0.2, first.close).start()
    lock, running = start._only_copy(storage, longest=10)
    assert running is None
    lock.close()
