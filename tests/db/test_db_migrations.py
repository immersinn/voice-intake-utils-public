# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest
from sqlalchemy import Engine, create_engine, inspect, text

from voiceintake.db import migrate
from voiceintake.db.models import Base
from voiceintake.db.seed import SEED_CATEGORIES, seed_categories

CLEAN_TABLES = {t.name for t in Base.metadata.sorted_tables}


@pytest.fixture
def scratch_url(db_url: str, migrated_engine: Engine) -> str:
    """A scratch database so upgrade/downgrade do not disturb the shared one."""
    admin = create_engine(db_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS vi_scratch"))
        conn.execute(text("CREATE DATABASE vi_scratch"))
    admin.dispose()
    return db_url.rsplit("/", 1)[0] + "/vi_scratch"


def _tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        insp = inspect(engine)
        return set(insp.get_table_names()) | set(insp.get_view_names())
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade(scratch_url: str) -> None:
    migrate.upgrade(scratch_url)
    assert CLEAN_TABLES <= _tables(scratch_url)
    assert "v_recording_status" in _tables(scratch_url)
    engine = create_engine(scratch_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM categories")).scalar() == 3
        assert conn.execute(text("SELECT count(*) FROM category_versions")).scalar() == 3
        rows = conn.execute(text("SELECT name, kind, origin, version, description FROM categories ORDER BY name")).all()
        assert {(r.name, r.kind) for r in rows} == {(c.name, c.kind) for c in SEED_CATEGORIES}
        assert {r.description for r in rows} == {c.description for c in SEED_CATEGORIES}
        assert {r.origin for r in rows} == {"seed"} and {r.version for r in rows} == {1}
        edited = conn.execute(text("SELECT DISTINCT edited_by FROM category_versions")).scalars().all()
        assert edited == ["seed"]

    migrate.downgrade(scratch_url, "0001")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM categories")).scalar() == 0
    migrate.downgrade(scratch_url, "base")
    assert _tables(scratch_url) <= {"alembic_version"}

    migrate.upgrade(scratch_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM categories")).scalar() == 3
    engine.dispose()


def test_seed_is_idempotent(migrated_engine: Engine, session) -> None:  # noqa: ANN001
    with migrated_engine.begin() as conn:
        seed_categories(conn)
        assert conn.execute(text("SELECT count(*) FROM categories")).scalar() == 3
        assert conn.execute(text("SELECT count(*) FROM category_versions")).scalar() == 3


def test_migrate_main_ok(settings, scratch_url: str, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
    from voiceintake.config import get_settings

    monkeypatch.setenv("DATABASE_URL", scratch_url)
    get_settings.cache_clear()
    assert migrate.main() == 0
    assert "head" in capsys.readouterr().out


def test_migrate_main_unreachable(settings, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
    from voiceintake.config import get_settings

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/z?connect_timeout=1")
    get_settings.cache_clear()
    assert migrate.main() == 1
    assert "unreachable" in capsys.readouterr().err


def test_env_falls_back_to_settings(settings, scratch_url: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """With no sqlalchemy.url in the alembic config, env.py uses get_settings().database_url."""
    from alembic import command
    from alembic.config import Config

    from voiceintake.config import get_settings

    monkeypatch.setenv("DATABASE_URL", scratch_url)
    get_settings.cache_clear()
    cfg = Config()
    cfg.set_main_option("script_location", str(migrate._PACKAGE_DIR / "migrations"))
    command.upgrade(cfg, "head")
    assert "jobs" in _tables(scratch_url)


def _columns(engine: Engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)}


_INSERT_REVIEW_AT_0004 = """
WITH rec AS (
    INSERT INTO recordings (id, sha256, size_bytes, original_name, raw_path, origin, status)
    VALUES (uuidv7(), repeat('a', 64), 1, 'n.mp3', 'raw-data/n.mp3', 'device', 'verified') RETURNING id
), tr AS (
    INSERT INTO transcripts (recording_id, status) SELECT id, 'done' FROM rec RETURNING id
), cv AS (
    INSERT INTO classifier_versions (fingerprint, provider, model, prompt_template, n_chars, schema_version,
                                     category_snapshot)
    VALUES (repeat('b', 64), 'anthropic', 'm', 'p', 10, 1, '[]') RETURNING id
), sug AS (
    INSERT INTO tag_suggestions (transcript_id, classifier_version_id, bucket, status)
    SELECT tr.id, cv.id, 'high', 'reviewed' FROM tr, cv RETURNING id
)
INSERT INTO reviews (suggestion_id, action, reviewer) SELECT id, 'discard', 'local' FROM sug
"""


def test_0005_round_trip_keeps_existing_reviews(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0004")
    engine = create_engine(scratch_url)
    try:
        assert not {"method", "transcript_issue", "note"} & _columns(engine, "reviews")
        assert "input_sha256" not in _columns(engine, "tag_suggestions")
        with engine.begin() as conn:
            conn.execute(text(_INSERT_REVIEW_AT_0004))

        migrate.upgrade(scratch_url, "0005")
        assert {"method", "transcript_issue", "note"} <= _columns(engine, "reviews")
        assert "input_sha256" in _columns(engine, "tag_suggestions")
        with engine.connect() as conn:
            review = conn.execute(text("SELECT action, method, transcript_issue, note FROM reviews")).one()
            assert tuple(review) == ("discard", "single", False, None)
            assert conn.execute(text("SELECT input_sha256 FROM tag_suggestions")).scalar() is None

        migrate.downgrade(scratch_url, "0004")
        assert not {"method", "transcript_issue", "note"} & _columns(engine, "reviews")
        assert "input_sha256" not in _columns(engine, "tag_suggestions")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM reviews")).scalar() == 1
            assert not conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname = 'ck_reviews_method'")).first()

        migrate.upgrade(scratch_url)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT method FROM reviews")).scalar() == "single"
    finally:
        engine.dispose()


_INSERT_DISCARDS_AT_0005 = """
WITH cv AS (
    INSERT INTO classifier_versions (fingerprint, provider, model, prompt_template, n_chars, schema_version,
                                     category_snapshot)
    VALUES (repeat('b', 64), 'anthropic', 'm', 'p', 10, 1, '[]') RETURNING id
), recs AS (
    INSERT INTO recordings (id, sha256, size_bytes, original_name, raw_path, origin, status, discarded_at)
    VALUES (uuidv7(), repeat('1', 64), 1, 'standing.mp3', 'raw-data/1.mp3', 'device', 'verified',
            now() - interval '3 days'),
           (uuidv7(), repeat('2', 64), 1, 'undone.mp3', 'raw-data/2.mp3', 'device', 'verified', NULL),
           (uuidv7(), repeat('3', 64), 1, 'accepted.mp3', 'raw-data/3.mp3', 'device', 'verified', NULL),
           (uuidv7(), repeat('4', 64), 1, 'rediscarded.mp3', 'raw-data/4.mp3', 'device', 'verified',
            now() - interval '1 day'),
           (uuidv7(), repeat('5', 64), 1, 'cycled.mp3', 'raw-data/5.mp3', 'device', 'verified',
            now() - interval '2 days')
    RETURNING id, original_name
), tr AS (
    INSERT INTO transcripts (recording_id, status) SELECT id, 'done' FROM recs RETURNING id, recording_id
), sug AS (
    INSERT INTO tag_suggestions (transcript_id, classifier_version_id, bucket, status)
    SELECT tr.id, cv.id, 'high', 'reviewed' FROM tr, cv, generate_series(1, 3) RETURNING id, transcript_id
), numbered AS (
    SELECT sug.id, recs.original_name, row_number() OVER (PARTITION BY recs.id ORDER BY sug.id) AS n
    FROM sug JOIN tr ON tr.id = sug.transcript_id JOIN recs ON recs.id = tr.recording_id
)
INSERT INTO reviews (suggestion_id, action, reviewer, reviewed_at)
SELECT id,
       CASE WHEN (original_name, n) IN (('accepted.mp3', 3), ('rediscarded.mp3', 2)) THEN 'accept' ELSE 'discard' END,
       'local',
       now() - interval '1 day' * (4 - n)
FROM numbered
"""


def test_0006_backfills_undone_on_discards_that_were_un_discarded(scratch_url: str) -> None:
    migrate.upgrade(scratch_url, "0005")
    engine = create_engine(scratch_url)
    try:
        assert "undone_at" not in _columns(engine, "reviews")
        with engine.begin() as conn:
            conn.execute(text(_INSERT_DISCARDS_AT_0005))

        migrate.upgrade(scratch_url, "0006")
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT rec.original_name, rv.action, rv.reviewed_at, rv.undone_at FROM reviews rv "
                    "JOIN tag_suggestions s ON s.id = rv.suggestion_id JOIN transcripts t ON t.id = s.transcript_id "
                    "JOIN recordings rec ON rec.id = t.recording_id ORDER BY rec.original_name, rv.reviewed_at"
                )
            ).all()
        by_name = {}
        for name, action, reviewed_at, undone_at in rows:
            by_name.setdefault(name, []).append((action, reviewed_at, undone_at))

        def undone(name: str) -> list[bool]:
            return [u is not None for _, _, u in by_name[name]]

        # still discarded and never un-discarded: the discards are the standing decision, nothing is undone
        assert undone("standing.mp3") == [False, False, False]
        # no longer discarded: every discard review is undone, at or after it was made
        assert undone("undone.mp3") == [True, True, True]
        assert all(u >= at for _, at, u in by_name["undone.mp3"])
        # un-discarded, re-tagged and accepted: both earlier discards are undone, the accept is untouched
        assert undone("accepted.mp3") == [True, True, False]
        # discarded again after an accept: the discard before the accept is undone, the standing one is not
        assert undone("rediscarded.mp3") == [True, False, False]
        # discard, un-discard, re-tag, discard (no accept between): the cycle began at the second review, so only the
        # first is undone; the third is a second discard of the standing cycle
        assert undone("cycled.mp3") == [True, False, False]

        migrate.downgrade(scratch_url, "0005")
        assert "undone_at" not in _columns(engine, "reviews")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM reviews")).scalar() == 15
    finally:
        engine.dispose()


def test_orm_metadata_matches_migrated_schema(migrated_engine: Engine) -> None:
    """Every ORM column exists in the migrated database with the same nullability."""
    insp = inspect(migrated_engine)
    for table in Base.metadata.sorted_tables:
        db_cols = {c["name"]: c for c in insp.get_columns(table.name)}
        assert {c.name for c in table.columns} == set(db_cols), table.name
        for col in table.columns:
            assert db_cols[col.name]["nullable"] == col.nullable, f"{table.name}.{col.name}"
