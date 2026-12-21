import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

from gmail_attachment_cleaner.database import MIGRATIONS, Base, kind_of, open_database


def test_migrations_build_exactly_the_tables_the_code_expects(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_attachment_ids_are_never_reused(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO messages VALUES ('a', 1, 't', '2020-01-01', '', 'x@y', 's', 1, 0, NULL)")
        )
        insert = (
            "INSERT INTO attachments (message_id, part, name, content_type, kind, size, inline, encoding) "
        )
        connection.execute(text(insert + "VALUES ('a', '2', 'f', 'image/jpeg', 'picture', 1, 0, 'base64')"))
        connection.execute(text("DELETE FROM attachments"))
        connection.execute(text(insert + "VALUES ('a', '2', 'g', 'image/jpeg', 'picture', 1, 0, 'base64')"))
        assert connection.execute(text("SELECT id FROM attachments")).scalar() == 2


def test_opening_an_existing_database_again_changes_nothing(tmp_path):
    open_database(tmp_path / "index.sqlite3").dispose()
    open_database(tmp_path / "index.sqlite3").dispose()


def test_an_index_from_before_recipients_is_emptied_so_the_next_scan_fetches_it_again(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'index.sqlite3'}")
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "70544bff9720")
        connection.execute(
            text("INSERT INTO messages VALUES ('a', 1, 't', '2020-01-01 00:00:00', '', 'x@y', 's', 10, 1)")
        )
        connection.execute(
            text("INSERT INTO attachments VALUES (1, 'a', '2', 'f.jpg', 'image/jpeg', 5, 0, 'base64')")
        )
        connection.execute(text("INSERT INTO text_parts VALUES (1, 'a', '1', 'plain', 'utf-8', '7bit', 5)"))
    engine.dispose()

    upgraded = open_database(tmp_path / "index.sqlite3")
    with upgraded.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM messages")).scalar() == 0
        assert connection.execute(text("SELECT count(*) FROM attachments")).scalar() == 0


@pytest.mark.parametrize(
    ("content_type", "name", "kind"),
    [
        ("image/jpeg", "IMG_1.JPG", "picture"),
        ("application/octet-stream", "IMG_2.HEIC", "picture"),
        ("video/quicktime", "clip.mov", "video"),
        ("application/pdf", "", "document"),
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "a.docx", "document"),
        ("application/octet-stream", "budget.xlsx", "document"),
        ("application/zip", "photos.zip", "other"),
    ],
)
def test_attachments_are_sorted_into_the_file_type_filter_kinds(content_type, name, kind):
    assert kind_of(content_type, name) == kind
