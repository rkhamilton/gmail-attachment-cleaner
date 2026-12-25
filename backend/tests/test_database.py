from contextlib import contextmanager

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from gmail_attachment_cleaner.database import MIGRATIONS, Base, Decision, kind_of, open_database
from gmail_attachment_cleaner.options import DownsizeSettings, last_downsize, saved_options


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


@contextmanager
def database_at(folder, revision: str):
    """A database as an earlier version of the app left it, to fill in."""
    engine = create_engine(f"sqlite:///{folder / 'index.sqlite3'}")
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)
        yield connection
    engine.dispose()


@pytest.mark.parametrize(
    ("before", "reached"), [("c17374af3c64", "f47a0c2e81b9"), ("a1b6d9305c7e", "d92f4b7c1e05")]
)
def test_an_update_cut_off_halfway_leaves_a_database_the_app_can_open(tmp_path, monkeypatch, before, reached):
    with database_at(tmp_path, before):
        pass
    real = command.upgrade

    def cut_off(config, revision):
        real(config, reached)
        raise KeyboardInterrupt

    monkeypatch.setattr(command, "upgrade", cut_off)
    with pytest.raises(KeyboardInterrupt):
        open_database(tmp_path / "index.sqlite3")
    monkeypatch.undo()
    engine = create_engine(f"sqlite:///{tmp_path / 'index.sqlite3'}")
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    engine.dispose()
    assert version == before
    open_database(tmp_path / "index.sqlite3").dispose()


@pytest.mark.parametrize(
    ("chosen", "settings"),
    [
        ('{"megapixels": 4, "quality": 90, "save": true}', DownsizeSettings(megapixels=4, quality=90)),
        (None, DownsizeSettings()),
    ],
)
def test_emails_queued_before_each_had_settings_keep_those_chosen_for_all(tmp_path, chosen, settings):
    with database_at(tmp_path, "d3a86f5b0e12") as connection:
        connection.execute(text("INSERT INTO decisions VALUES ('a', 'downsize', '2020-01-01', NULL)"))
        connection.execute(text("INSERT INTO decisions VALUES ('b', 'remove', '2020-01-01', NULL)"))
        if chosen:
            connection.execute(text("INSERT INTO remembered VALUES ('cleaning', :it)"), {"it": chosen})
    engine = open_database(tmp_path / "index.sqlite3")
    with Session(engine) as session:
        kept = {d.message_id: d.settings for d in session.scalars(select(Decision))}
    assert DownsizeSettings.model_validate_json(kept.pop("a")) == settings
    assert kept == {"b": None}
    assert last_downsize(engine).get() == settings
    assert saved_options(engine).get().save == (chosen is not None)


def test_emails_left_alone_on_purpose_before_count_as_skipped_now(tmp_path):
    results = [
        ("failed", "only_text"),
        ("failed", "check"),
        ("failed", None),
        ("keep", "small"),
        ("remove", None),
    ]
    with database_at(tmp_path, "d92f4b7c1e05") as connection:
        for n, (status, reason) in enumerate(results):
            row = {"id": str(n), "status": status, "reason": reason}
            connection.execute(
                text(
                    "INSERT INTO decisions (message_id, status, marked_at, reason)"
                    " VALUES (:id, :status, '2020-01-01', :reason)"
                ),
                row,
            )
            connection.execute(
                text(
                    "INSERT INTO cleaned (run_id, state, reason, mark, message_id, thread_id, labels, date,"
                    " sender_name, sender_address, subject, size, copy_size, files)"
                    " VALUES (1, :status, :reason, '', :id, '', '', '2020-01-01', '', '', '', 1, 0, '[]')"
                ),
                row,
            )
    with open_database(tmp_path / "index.sqlite3").connect() as connection:
        statuses = (
            connection.execute(text("SELECT status FROM decisions ORDER BY message_id")).scalars().all()
        )
        states = connection.execute(text("SELECT state FROM cleaned ORDER BY message_id")).scalars().all()
    assert statuses == states == ["skipped", "failed", "failed", "keep", "remove"]


def test_large_pictures_given_up_on_before_get_their_thumbnails_now(tmp_path):
    with database_at(tmp_path, "f47a0c2e81b9") as connection:
        connection.execute(
            text("INSERT INTO messages VALUES ('a', 1, 't', '2020-01-01', '', 'x@y', 's', 1, 0, NULL)")
        )
        for part, kind, size, thumbnail in [
            ("2", "picture", 5_000_000, "none"),
            ("3", "picture", 5_000, "none"),  # small, so it was tried whole
            ("4", "picture", 5_000_000, "ready"),
            ("5", "document", 5_000_000, None),
        ]:
            connection.execute(
                text(
                    "INSERT INTO attachments"
                    " (message_id, part, name, content_type, kind, size, inline, encoding, thumbnail)"
                    " VALUES ('a', :part, 'f', 'x/y', :kind, :size, 0, 'base64', :thumbnail)"
                ),
                {"part": part, "kind": kind, "size": size, "thumbnail": thumbnail},
            )
    with open_database(tmp_path / "index.sqlite3").connect() as connection:
        found = connection.execute(text("SELECT thumbnail FROM attachments ORDER BY part")).scalars().all()
    assert found == ["large", "none", "ready", None]


def test_an_index_from_before_recipients_is_emptied_so_the_next_scan_fetches_it_again(tmp_path):
    with database_at(tmp_path, "70544bff9720") as connection:
        connection.execute(
            text("INSERT INTO messages VALUES ('a', 1, 't', '2020-01-01 00:00:00', '', 'x@y', 's', 10, 1)")
        )
        connection.execute(
            text("INSERT INTO attachments VALUES (1, 'a', '2', 'f.jpg', 'image/jpeg', 5, 0, 'base64')")
        )
        connection.execute(text("INSERT INTO text_parts VALUES (1, 'a', '1', 'plain', 'utf-8', '7bit', 5)"))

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
