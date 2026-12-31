# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0008: the `worker_status` table (adopt-fluid-speech-pro task 1.8)."""

import pytest
from sqlalchemy import Engine, create_engine, inspect, text

from voiceintake.db import migrate


@pytest.fixture
def scratch_url(db_url: str, migrated_engine: Engine) -> str:
    admin = create_engine(db_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS vi_scratch"))
        conn.execute(text("CREATE DATABASE vi_scratch"))
    admin.dispose()
    return db_url.rsplit("/", 1)[0] + "/vi_scratch"


def test_0008_creates_and_drops_worker_status(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0007")
    engine = create_engine(scratch_url)
    try:
        assert "worker_status" not in inspect(engine).get_table_names()
        migrate.upgrade(scratch_url, "0008")
        insp = inspect(engine)
        cols = {c["name"]: c["nullable"] for c in insp.get_columns("worker_status")}
        assert cols == {
            "id": False,
            "started_at": False,
            "last_seen_at": False,
            "stt_model_name": True,
            "stt_model_version": True,
            "stt_state": False,
        }
        assert insp.get_pk_constraint("worker_status")["constrained_columns"] == ["id"]
        migrate.downgrade(scratch_url, "0007")
        assert "worker_status" not in inspect(engine).get_table_names()
        migrate.upgrade(scratch_url, "0008")
        assert "worker_status" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
