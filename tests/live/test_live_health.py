# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: health and the worker container (UAT M2 step 1)."""

import os
import time
from datetime import datetime

import httpx
import pytest

from .otel_files import Telemetry
from .stack import container_id, docker_inspect

pytestmark = pytest.mark.live

STARTUP_GRACE_S = 120  # a worker younger than this may not have exported its start-up spans yet


def test_health_db_ok_and_worker_ready(api: httpx.Client) -> None:
    response = api.get("/api/health")
    body = response.json()
    assert response.status_code == 200, f"GET /api/health answered {response.status_code}: {body}"
    assert body["db"] == "ok", f"database not ok: {body}"
    assert "stt_model_cached" not in body, f"the retired field is back: {body}"
    worker = body["worker"]
    assert worker["state"] == "ok", f"the worker is not seen within 11 minutes: {body}"
    assert worker["stt_state"] == "ready", f"the worker cannot transcribe: {body}"


def _worker() -> tuple[str, datetime]:
    cid = container_id("worker")
    assert cid, "no worker container (is the stack up? `make compose-up`)"
    return cid, datetime.fromisoformat(docker_inspect(cid, "{{.State.StartedAt}}"))


def test_worker_container_is_healthy(compose_ready: None) -> None:
    cid, _ = _worker()
    health = docker_inspect(cid, "{{.State.Health.Status}}")
    assert health == "healthy", f"worker container health is {health!r}, expected 'healthy'"


def test_model_not_redownloaded_since_the_worker_started(compose_ready: None, telemetry: Telemetry) -> None:
    _, started = _worker()
    started_s = started.timestamp()
    downloads = [s for s in telemetry.worker_spans if s.name == "stt.model_download" and s.start_ns / 1e9 > started_s]
    # a cold cache (CI, VI_LIVE_ALLOW_MODEL_DOWNLOAD) allows exactly one download; a second one is still a failure
    allowed = 1 if os.environ.get("VI_LIVE_ALLOW_MODEL_DOWNLOAD") else 0
    assert len(downloads) <= allowed, (
        f"the worker (started {started.isoformat()}) downloaded the model {len(downloads)} time(s), {allowed} allowed: "
        f"stt.model_download trace(s) {sorted({s.trace_id for s in downloads})}"
    )
    # a worker that exported no engine start-up span would pass the check above for the wrong reason
    inits = [s for s in telemetry.worker_spans if s.name == "worker.engine_init" and s.start_ns / 1e9 > started_s]
    if not inits and time.time() - started_s < STARTUP_GRACE_S:
        pytest.skip(
            f"worker started {started.isoformat()}, under {STARTUP_GRACE_S} s ago: its spans may not be exported"
        )
    oldest = telemetry.oldest_ns
    if not inits and oldest is not None and started_s * 1e9 < oldest:
        # a long-running worker: its start-up trace has rotated out of logs/otel, so neither check can be made
        oldest_at = datetime.fromtimestamp(oldest / 1e9).astimezone().isoformat()
        pytest.skip(f"worker started {started.isoformat()}, before the oldest span on disk ({oldest_at}): rotated out")
    assert inits, (
        f"no worker.engine_init span since the worker started ({started.isoformat()}): is telemetry exporting?"
    )
