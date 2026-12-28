import contextlib
import ssl
import threading
import time
from datetime import timedelta
from socketserver import BaseRequestHandler, TCPServer

import pytest
import trustme

from gmail_attachment_cleaner import cleaner, gmail, options, runner, scan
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

    def start(messages, contents=None, indexed=False) -> App:
        """`indexed` if the database has the emails already."""
        started.append(App(engine, tmp_path, messages, contents, indexed))
        return started[-1]

    yield start
    for app in started:
        app.close()
        app.check_nothing_is_lost()
        lost = [i for i in app.lost if i not in app.may_go]
        assert not lost, f"lost: {lost}"


@pytest.fixture
def impostor():
    """Starts a server on this computer that has a certificate for `name`, from an authority of its own."""
    servers = []

    def start(name="127.0.0.1"):
        authority, heard = trustme.CA(), []
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        authority.issue_cert(name).configure_cert(context)

        class Handler(BaseRequestHandler):
            def handle(self):
                self.request.settimeout(5)
                with (
                    contextlib.suppress(OSError),  # the other side hung up
                    context.wrap_socket(self.request, server_side=True) as connection,
                ):
                    connection.sendall(b"* OK Gimap ready\r\n")
                    if sent := connection.recv(4096):
                        heard.append(sent)

        server = TCPServer(("127.0.0.1", 0), Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        server.authority, server.heard, server.port = authority, heard, server.server_address[1]
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def limit_a_day(monkeypatch, downloads=None, uploads=None):
    """Change what the app allows itself in a day, about, at the usual 60% of Google's limits."""
    if downloads:
        monkeypatch.setattr(options, "GOOGLES_DOWNLOADS", downloads * 100 // 60)
    if uploads:
        monkeypatch.setattr(options, "GOOGLES_UPLOADS", uploads * 100 // 60)


def wait_for(condition, timeout=5.0):
    """Wait for something a background thread does."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.01)
