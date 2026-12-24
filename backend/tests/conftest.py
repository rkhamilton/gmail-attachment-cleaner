import time
from datetime import timedelta

import pytest

from gmail_attachment_cleaner import cleaner, gmail, runner, scan
from gmail_attachment_cleaner.database import open_database


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch):
    monkeypatch.setattr(scan, "QUICK_WAIT", 0)


@pytest.fixture
def engine(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    yield engine
    engine.dispose()


@pytest.fixture
def start_app(engine, tmp_path, monkeypatch):
    """Starts the parts of the app that a run uses, waiting for nothing, and checks that no email is lost."""
    from .running import App

    monkeypatch.setattr(cleaner, "LOOK_AGAIN", 0)
    monkeypatch.setattr(cleaner, "NOT_YET", timedelta(0))
    monkeypatch.setattr(runner, "BACKOFF", (0, 0, 0))
    monkeypatch.setattr(runner, "OFFLINE_WAIT", 0.01)
    monkeypatch.setattr(runner, "CLOCK_CHECK", 0.02)
    monkeypatch.setattr(gmail, "UNITS_PER_MINUTE", 10**9)
    started = []

    def start(messages, contents=None) -> App:
        started.append(App(engine, tmp_path, messages, contents))
        return started[-1]

    yield start
    for app in started:
        app.close()
        app.check_nothing_is_lost()
        lost = [i for i in app.lost if i not in app.may_go]
        assert not lost, f"lost: {lost}"


def wait_for(condition, timeout=5.0):
    """Wait for something a background thread does."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.01)
