"""Alembic environment. The app runs migrations through database.migrate(), passing its own connection."""

from alembic import context
from sqlalchemy import create_engine

from gmail_attachment_cleaner.database import Base

config = context.config


def run(connection) -> None:
    # render_as_batch lets Alembic change SQLite tables, which don't support most ALTER statements.
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    run(connection)
else:
    # Command-line use by developers, for example `alembic revision --autogenerate`.
    with create_engine(config.get_main_option("sqlalchemy.url")).connect() as connection:
        run(connection)
