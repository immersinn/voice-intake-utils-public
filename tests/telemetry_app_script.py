# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real API app in a fresh process, for tests/test_telemetry.py (task 7.9).

FastAPI's built-in telemetry reads the global OTel providers, which can be set only once per process, so the test
runs this script as a subprocess: `python telemetry_app_script.py <logs-dir> <database-url> <up|down>`. It sends a few
requests through `TestClient` (the lifespan runs `init_telemetry`; leaving the `with` block shuts it down and
flushes the JSONL fallback file under `<logs-dir>/otel/`). Mode `up` expects a reachable database and makes
`GET /api/stats` fail with an unhandled error; mode `down` expects none, so every query fails.
"""

import sys

from fastapi.testclient import TestClient

from voiceintake.api.app import create_app
from voiceintake.api.routers import system
from voiceintake.config import Settings

MISSING_RECORDING = "00000000-0000-0000-0000-000000000000"


def boom(*_: object, **__: object) -> None:
    raise RuntimeError("boom")


def main(logs_dir: str, database_url: str, mode: str) -> None:
    settings = Settings(_env_file=None, LOGS_DIR=logs_dir, OTEL_EXPORTER_OTLP_ENDPOINT="", DATABASE_URL=database_url)  # pyright: ignore[reportCallIssue]
    if mode == "up":
        system.compute_stats = boom  # pyright: ignore[reportAttributeAccessIssue]
    with TestClient(create_app(settings), raise_server_exceptions=False, base_url="http://127.0.0.1") as client:
        for _ in range(3):
            client.get("/api/health")
        if mode == "up":
            client.get(f"/api/recordings/{MISSING_RECORDING}")
        client.get("/api/stats")


if __name__ == "__main__":
    main(*sys.argv[1:4])
