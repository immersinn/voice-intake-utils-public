# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alembic environment. The URL comes from the alembic config, else from `get_settings().database_url`."""

from alembic import context
from sqlalchemy import create_engine

from voiceintake.config import get_settings


def _url() -> str:
    return context.config.get_main_option("sqlalchemy.url") or get_settings().database_url


def run_migrations_offline() -> (
    None
):  # pragma: no cover -- offline SQL mode is unused: the seed needs a live connection
    context.configure(url=_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():  # pragma: no cover -- see run_migrations_offline
    run_migrations_offline()
else:
    run_migrations_online()
