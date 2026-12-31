# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the live-stack suite (`make test-live`).

The suite talks to the running Compose stack and its real data, read-only: the API (`VI_LIVE_API`), the host folders the
containers bind-mount (`transcriptions/`, `logs/otel/`, `raw-data/`) and `docker compose ... run cli vi ...`.
It runs no write-capable command on the live stack: `vi transcribe` with `--pending`, `--recording` or
`--outdated` is refused by `_vi` unless the stack is a throwaway one (`stack.THROWAWAY`;
`deploy/throwaway-stack.sh env`), and the tests that need those flags skip on the live stack (`throwaway_only`).
It never requests the database fixtures of `tests/conftest.py` (`db_url`, `migrated_engine`, `session`), which create
and truncate a database. Per-recording tests are parametrised from one API snapshot, so a failure names the recording.
"""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from .otel_files import Telemetry, load_telemetry
from .stack import (
    API_URL,
    OTEL_DIR,
    SUMMARY,
    THROWAWAY,
    Case,
    Stack,
    Unavailable,
    compose_unavailable_reason,
    live_selected,
    snapshot,
)

# Spans that are not part of a transcript's trace but show what the worker did at start-up.
EVENT_SPANS = frozenset({"stt.model_download", "worker.engine_init"})

_PARAMETRISED = {"done_case": "done", "superseded_case": "superseded"}


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrise `done_case` / `superseded_case` over the transcripts in the API, ids = original file names."""
    for argname, status in _PARAMETRISED.items():
        if argname not in metafunc.fixturenames:
            continue
        snap = snapshot() if live_selected(metafunc.config) else None
        if isinstance(snap, Stack):
            cases = snap.with_status(status)
            metafunc.parametrize(argname, [c.transcript_id for c in cases], ids=[c.name for c in cases], indirect=True)
        else:
            # default run (live deselected) or API down: one placeholder; the `stack` fixture skips or fails first
            metafunc.parametrize(argname, [None], ids=["unavailable"], indirect=True)


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if SUMMARY:
        terminalreporter.section("live stack summary")
        for line in SUMMARY:
            terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def stack() -> Stack:
    snap = snapshot()
    if isinstance(snap, Unavailable):
        if snap.skip:
            pytest.skip(snap.reason)
        pytest.fail(snap.reason, pytrace=False)
    return snap


@pytest.fixture(scope="session")
def api(stack: Stack) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=API_URL, timeout=20) as client:
        yield client


@pytest.fixture
def done_case(request: pytest.FixtureRequest, stack: Stack) -> Case:
    transcript_id = getattr(request, "param", None)
    if transcript_id is None:
        pytest.skip("live parametrisation was not collected (run `make test-live`, i.e. `pytest -m live tests/live`)")
    return stack.case(transcript_id)


@pytest.fixture
def superseded_case(request: pytest.FixtureRequest, stack: Stack) -> Case:
    transcript_id = getattr(request, "param", None)
    if transcript_id is None:
        pytest.skip("live parametrisation was not collected (run `make test-live`, i.e. `pytest -m live tests/live`)")
    return stack.case(transcript_id)


@pytest.fixture
def throwaway_only() -> None:
    """Skip a test that runs a write-capable `vi transcribe` flag unless the suite targets a throwaway stack."""
    if not THROWAWAY:
        pytest.skip(
            "throwaway stacks only: this test runs a `vi transcribe` flag that can queue work, and the live suite "
            "never does that on the live stack (make fresh-run, also run by the CI e2e job, runs it)"
        )


@pytest.fixture(scope="session")
def compose_ready(stack: Stack) -> None:
    reason = compose_unavailable_reason()
    if reason is not None:
        pytest.skip(f"docker compose checks need docker and .env: {reason}")


@pytest.fixture(scope="session")
def telemetry(stack: Stack) -> Telemetry:
    """The vi-worker spans of every done transcript's trace plus start-up spans, parsed once from logs/otel/."""
    wanted = {c.trace_id for c in stack.with_status("done") if c.trace_id}
    return load_telemetry(OTEL_DIR, wanted, EVENT_SPANS)
