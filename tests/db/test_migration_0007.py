# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0007: `transcripts.supersede_reason` and its CHECK (adopt-fluid-speech-pro tasks 3.1, 3.2)."""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from voiceintake.db import migrate
from voiceintake.transfer.backfill import BACKFILL_REASON

CHECK = "ck_transcripts_supersede_reason"


@pytest.fixture
def scratch_url(db_url: str, migrated_engine: Engine) -> str:
    admin = create_engine(db_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS vi_scratch"))
        conn.execute(text("CREATE DATABASE vi_scratch"))
    admin.dispose()
    return db_url.rsplit("/", 1)[0] + "/vi_scratch"


def _columns(engine: Engine) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("transcripts")}


def _checks(engine: Engine) -> set[str]:
    return {str(c["name"]) for c in inspect(engine).get_check_constraints("transcripts")}


def _recording(conn, sha: str) -> str:  # noqa: ANN001
    return conn.execute(
        text(
            "INSERT INTO recordings (id, sha256, size_bytes, original_name, raw_path, origin, status, pulled_at)"
            " VALUES (uuidv7(), :sha, 1, 'a.mp3', '/x/a.mp3', 'backfill', 'verified', now()) RETURNING id"
        ),
        {"sha": sha},
    ).scalar_one()


def _transcript(conn, rid: str, status: str, version: int, reason: str | None = None) -> None:  # noqa: ANN001
    """Insert through whichever column set exists: `supersede_reason` only when a reason is given."""
    if reason is None:
        stmt = text("INSERT INTO transcripts (recording_id, version, status) VALUES (:r, :v, :s)")
    else:
        stmt = text(
            "INSERT INTO transcripts (recording_id, version, status, supersede_reason) VALUES (:r, :v, :s, :reason)"
        )
    conn.execute(stmt, {"r": rid, "v": version, "s": status, "reason": reason})


def test_the_backfill_and_the_migration_write_the_same_reason() -> None:
    path = Path(migrate.__file__).parent / "migrations" / "versions" / "0007_transcript_supersede_reason.py"
    spec = importlib.util.spec_from_file_location("m0007", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.BACKFILL_REASON == BACKFILL_REASON


def test_upgrade_fills_the_reason_of_a_backfilled_row_and_adds_the_check(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0006")
    engine = create_engine(scratch_url)
    try:
        assert "supersede_reason" not in _columns(engine)
        with engine.begin() as conn:
            rid = _recording(conn, "a" * 64)
            _transcript(conn, rid, "superseded", 1)
            _transcript(conn, rid, "done", 2)
        migrate.upgrade(scratch_url, "0007")
        assert "supersede_reason" in _columns(engine)
        assert CHECK in _checks(engine)
        with engine.connect() as conn:
            rows = dict(conn.execute(text("SELECT status, supersede_reason FROM transcripts")).all())
        assert rows == {"superseded": BACKFILL_REASON, "done": None}
    finally:
        engine.dispose()


def test_the_check_refuses_a_done_row_with_a_reason_and_a_superseded_row_without(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0007")
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as conn:
            rid = _recording(conn, "b" * 64)
        for status, reason in (("done", "model switch: x"), ("superseded", None), ("failed", "why")):
            with pytest.raises(IntegrityError, match=CHECK), engine.begin() as conn:
                _transcript(conn, rid, status, 1, reason)
        with engine.begin() as conn:
            _transcript(conn, rid, "superseded", 1, "model switch: a 1 -> b 2")
            _transcript(conn, rid, "done", 2)
    finally:
        engine.dispose()


def test_downgrade_drops_the_column_and_the_check_and_keeps_the_rest(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0007")
    engine = create_engine(scratch_url)
    try:
        before = _columns(engine) - {"supersede_reason"}
        with engine.begin() as conn:
            rid = _recording(conn, "c" * 64)
            _transcript(conn, rid, "superseded", 1, "model switch: a 1 -> b 2")
        migrate.downgrade(scratch_url, "0006")
        assert "supersede_reason" not in _columns(engine)
        assert CHECK not in _checks(engine)
        assert _columns(engine) == before
        with engine.connect() as conn:
            assert conn.execute(text("SELECT status FROM transcripts")).scalar_one() == "superseded"
    finally:
        engine.dispose()
