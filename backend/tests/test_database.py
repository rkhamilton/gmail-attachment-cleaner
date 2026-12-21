from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from gmail_attachment_cleaner.database import Base, open_database


def test_migrations_build_exactly_the_tables_the_code_expects(tmp_path):
    engine = open_database(tmp_path / "index.sqlite3")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_opening_an_existing_database_again_changes_nothing(tmp_path):
    open_database(tmp_path / "index.sqlite3").dispose()
    open_database(tmp_path / "index.sqlite3").dispose()
