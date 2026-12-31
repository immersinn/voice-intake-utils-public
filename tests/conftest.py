# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared Postgres fixtures: `db_url`, `migrated_engine`, `session`, `settings`.

The suite TRUNCATEs every table, so it never reads `DATABASE_URL` (which may point at real data). Set
`VI_TEST_DATABASE_URL` to use a database you own for tests. Without it, a throwaway `postgres:18`
container is started on a random 127.0.0.1 port and removed at the end.
"""

import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from voiceintake.config import Settings, get_settings
from voiceintake.db import migrate
from voiceintake.db.models import Base
from voiceintake.db.seed import seed_categories

PG_IMAGE = "postgres:18"
PG_USER = PG_DB = "voiceintake"
PG_PASSWORD = "voiceintake"  # noqa: S105 -- throwaway test container credential
READY_TIMEOUT_S = 60


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- test-only docker invocation with fixed arguments
        ["docker", *args],  # noqa: S607 -- test-only docker invocation
        capture_output=True,
        text=True,
        check=check,
        timeout=120,
    )


def _wait_ready(name: str, url: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        # -h 127.0.0.1 skips the init-time server, which only listens on the unix socket
        ready = _docker("exec", name, "pg_isready", "-h", "127.0.0.1", "-U", PG_USER, check=False)
        if ready.returncode == 0:
            try:
                with psycopg.connect(url.replace("+psycopg", ""), connect_timeout=2):
                    return
            except psycopg.OperationalError:
                pass
        time.sleep(0.5)
    logs = _docker("logs", name, check=False).stdout[-2000:]
    raise RuntimeError(f"postgres container {name} not ready after {READY_TIMEOUT_S}s:\n{logs}")


@pytest.fixture(autouse=True)
def no_claude_api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test off the Claude API: no key or token from the environment and an unroutable base URL. Only the
    `llm`-marked live smoke test (`make test-llm`) sees the real environment."""
    if request.node.get_closest_marker("llm") is not None:
        return
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://anthropic.invalid")


@pytest.fixture(scope="session")
def db_url() -> Iterator[str]:
    env_url = os.environ.get("VI_TEST_DATABASE_URL")
    if env_url:
        yield env_url
        return
    if shutil.which("docker") is None or _docker("info", check=False).returncode != 0:
        pytest.skip("no VI_TEST_DATABASE_URL and no working docker: cannot provide a PostgreSQL 18 database")
    name = f"vi-test-pg-{uuid.uuid4().hex[:8]}"
    _docker(
        "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1:0:5432",
        "-e", f"POSTGRES_USER={PG_USER}", "-e", f"POSTGRES_PASSWORD={PG_PASSWORD}", "-e", f"POSTGRES_DB={PG_DB}",
        PG_IMAGE,
    )  # fmt: skip
    try:
        mapping = _docker("port", name, "5432/tcp").stdout.splitlines()[0]
        port = mapping.rsplit(":", 1)[1]
        url = f"postgresql+psycopg://{PG_USER}:{PG_PASSWORD}@127.0.0.1:{port}/{PG_DB}"
        _wait_ready(name, url)
        yield url
    finally:
        _docker("rm", "-f", name, check=False)


@pytest.fixture(scope="session")
def migrated_engine(db_url: str) -> Iterator[Engine]:
    migrate.upgrade(db_url)
    engine = create_engine(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session(migrated_engine: Engine) -> Iterator[Session]:
    with Session(migrated_engine, expire_on_commit=False) as s:
        yield s
        s.rollback()
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with migrated_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        seed_categories(conn)


@pytest.fixture
def settings(db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    # run from tmp_path so Settings() finds no .env file
    monkeypatch.chdir(tmp_path)
    values = {
        "DATABASE_URL": db_url,
        "RAW_DATA_DIR": str(tmp_path / "raw-data"),
        "TRANSCRIPTS_DIR": str(tmp_path / "transcriptions"),
        "LOGS_DIR": str(tmp_path / "logs"),
        "API_ALLOWED_HOSTS": "127.0.0.1,localhost,api,testserver",  # TestClient sends Host: testserver
        "OTEL_EXPORTER_OTLP_ENDPOINT": "",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def fluid_model_dir() -> Path:
    """The Fluid model folder for the slow tests: `$VI_STT_CACHE/fluid-speech-pro` (`deploy/fetch-model.py --dest`)."""
    folder = Path(os.environ.get("VI_STT_CACHE") or "model-cache") / "fluid-speech-pro"
    if not (folder / ".complete").is_file():
        pytest.skip(f"no model in {folder} (no .complete marker); run deploy/fetch-model.py --dest {folder} first")
    return folder
