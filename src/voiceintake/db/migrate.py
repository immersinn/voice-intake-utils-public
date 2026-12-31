# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run Alembic programmatically: `upgrade`, `downgrade` and `python -m voiceintake.db.migrate`."""

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from voiceintake.config import get_settings

_PACKAGE_DIR = Path(__file__).resolve().parent


def _config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_PACKAGE_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(_config(url), revision)


def downgrade(url: str, revision: str) -> None:
    command.downgrade(_config(url), revision)


def main() -> int:
    url = get_settings().database_url
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        print(f"migrate: database unreachable: {exc.orig}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    upgrade(url)
    print("migrate: database is at head")
    return 0


if __name__ == "__main__":  # pragma: no cover -- thin module entry point, main() is tested
    sys.exit(main())
