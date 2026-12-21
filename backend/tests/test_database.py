from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

from gmail_attachment_cleaner.database import MIGRATIONS, Base, open_database


def test_migrations_build_exactly_the_tables_the_code_expects(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_opening_an_existing_database_again_changes_nothing(tmp_path):
    open_database(tmp_path / "index.sqlite3").dispose()
    open_database(tmp_path / "index.sqlite3").dispose()


def test_an_index_from_before_text_parts_is_emptied_so_the_next_scan_fetches_it_again(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'index.sqlite3'}")
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "2ae4aa2cd654")
        connection.execute(
            text("INSERT INTO messages VALUES ('a', 1, 't', '2020-01-01 00:00:00', '', 'x@y', 's', 10, 1)")
        )
        connection.execute(text("INSERT INTO attachments VALUES (1, 'a', '2', 'f.jpg', 'image/jpeg', 5, 0)"))
    engine.dispose()

    upgraded = open_database(tmp_path / "index.sqlite3")
    with upgraded.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM messages")).scalar() == 0
        assert connection.execute(text("SELECT count(*) FROM attachments")).scalar() == 0
