import time

import pytest

from gmail_attachment_cleaner import marks as marks_module
from gmail_attachment_cleaner import scan
from gmail_attachment_cleaner.database import open_database


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch):
    monkeypatch.setattr(scan, "QUICK_WAIT", 0)


@pytest.fixture
def downsize_ready(monkeypatch):
    monkeypatch.setattr(marks_module, "DOWNSIZE_READY", True)


@pytest.fixture
def engine(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    yield engine
    engine.dispose()


def wait_for(condition, timeout=5.0):
    """Wait for something a background thread does."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.01)
