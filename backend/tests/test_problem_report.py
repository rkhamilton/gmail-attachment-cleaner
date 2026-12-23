"""The problem report is attached to public issues, so it must never say whose email it is about."""

import logging

import pytest
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.core import Core
from gmail_attachment_cleaner.database import open_database
from gmail_attachment_cleaner.problem_report import LINES, problem_report, without_private
from gmail_attachment_cleaner.report import all_accounts
from gmail_attachment_cleaner.scan import add_messages
from gmail_attachment_cleaner.storage import Storage

from .fakes import FakeGmail, FakeGoogle, message


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("Signed in as pat.doe@example.com again", "Signed in as (address) again"),
        ("<pat@example.com>: refused", "<(address)>: refused"),
        (
            "FileNotFoundError(2, 'No such file', '/Users/pat/My Photos/dog.jpg')",
            "FileNotFoundError(2, (removed), (removed))",
        ),
        (r"[WinError 5] Access denied: 'C:\\Users\\Pat\\it\'s.pdf'", "[WinError 5] Access denied: (removed)"),
        (r"Can't write C:\Users\Pat Doe\Gmail Attachments", "Can't write (path)"),
        ("Can't write /Volumes/Pat Doe/Photos", "Can't write (path)"),
        ("Unexpected answer: b'Dear Pat, the resul", "Unexpected answer: (removed)"),
        ("Couldn't connect, so it's offline", "Couldn't connect, so it's offline"),
        ("'NoneType' object is not subscriptable", "'NoneType' object is not subscriptable"),
    ],
)
def test_what_an_error_quotes_is_removed_and_its_meaning_stays(line, said):
    assert without_private([line]) == [said]


def test_a_traceback_keeps_where_the_code_failed_but_not_whose_computer_it_is():
    code = '    raise ValueError("no parts")'
    assert without_private(
        [
            '  File "/Users/pat/apps/cleaner/backend/src/gmail_attachment_cleaner/imap.py", line 12, in read',
            code,
            r'  File "C:\Users\Pat\.venv\Lib\site-packages\sqlalchemy\engine.py", line 3, in run',
            "ValueError: 'Holiday plans'",
            "    'more of the plans'",
        ]
    ) == [
        '  File "gmail_attachment_cleaner/imap.py", line 12, in read',
        code,
        '  File "sqlalchemy/engine.py", line 3, in run',
        "ValueError: (removed)",
        "    (removed)",
    ]


@pytest.fixture
def storage(tmp_path):
    storage = Storage(tmp_path)
    storage.log_dir.mkdir(parents=True, exist_ok=True)
    return storage


def make_account(storage, name="one"):
    engine = open_database(storage.root / "accounts" / name / "index.sqlite3")
    add_messages(
        engine,
        [message(1, sender=("Zelda", "z@example.com"), subject="Secret", files=[("will.pdf", "a/pdf", 9)])],
    )
    engine.dispose()


def report_of(storage) -> str:
    gmail = FakeGmail()
    return problem_report(storage, Core(storage, FakeGoogle(), gmail.open, gmail.send).state())


def test_the_report_has_the_latest_log_and_the_counts_but_nothing_from_an_email(storage):
    make_account(storage)
    (storage.log_dir / "app.log.1").write_text("the oldest line\n" + "older\n" * (LINES - 1))
    (storage.log_dir / "app.log").write_text("the newest line\n")
    said = report_of(storage)
    assert "the newest line" in said
    assert "the oldest line" not in said
    assert "Account 1" in said
    for private in ("Zelda", "z@example.com", "Secret", "will"):
        assert private not in said


def test_a_damaged_account_doesnt_prevent_the_report(storage):
    make_account(storage, "one")
    damaged = storage.root / "accounts" / "two" / "index.sqlite3"
    damaged.parent.mkdir(parents=True)
    damaged.write_bytes(b"not a database" * 100)
    (storage.log_dir / "app.log").write_text("what went wrong\n")
    said = report_of(storage)
    assert "what went wrong" in said
    assert "damaged" in said


def test_counting_an_account_never_changes_it(storage):
    make_account(storage)
    path = storage.root / "accounts" / "one" / "index.sqlite3"
    before = path.read_bytes()
    all_accounts(storage.root)
    assert path.read_bytes() == before


def test_a_database_error_in_the_log_doesnt_quote_an_email(tmp_path, caplog):
    engine = open_database(tmp_path / "index.sqlite3")
    add_messages(engine, [message(1, subject="Holiday plans")])
    try:
        with Session(engine) as session:
            session.connection().exec_driver_sql(
                "select * from nowhere where subject = ?", ("Holiday plans",)
            )
    except Exception:
        logging.getLogger("test").exception("Failed")
    engine.dispose()
    assert "nowhere" in caplog.text
    assert "('Holiday plans',)" not in caplog.text
