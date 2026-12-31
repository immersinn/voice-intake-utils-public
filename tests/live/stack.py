# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only access to the running stack for the live suite: API snapshot, host paths and `docker compose`.

Nothing here opens the database or writes to `transcriptions/`, `logs/otel/` or `raw-data/`. The API is the only
source of database state; files are read straight from the repository folders the containers bind-mount.
"""

import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

API_URL = os.environ.get("VI_LIVE_API", "http://127.0.0.1:8000").rstrip("/")
JAEGER_URL = os.environ.get("VI_LIVE_JAEGER", "http://127.0.0.1:16686").rstrip("/")

REPO_ROOT = Path(__file__).resolve().parents[2]
# The live stack by default. Against a throwaway stack, `eval "$(deploy/throwaway-stack.sh env)"` sets these:
#   VI_LIVE_DATA_ROOT         host folder holding raw-data/, transcriptions/, logs/ (default: the repository root)
#   VI_LIVE_COMPOSE_PROJECT   the Compose project (`-p`; default: the one named in deploy/compose.yaml)
#   VI_LIVE_COMPOSE_FILES     os.pathsep-separated compose files (default deploy/compose.yaml)
#   VI_LIVE_COMPOSE_ENV_FILES os.pathsep-separated env files, handed to compose by name only (default .env)
#   VI_LIVE_THROWAWAY         `1`: the stack is a throwaway one; with a Compose project other than the live one it
#                             allows the write-capable `vi transcribe` flags (see `check_vi_args`)
DATA_ROOT = Path(os.environ.get("VI_LIVE_DATA_ROOT") or REPO_ROOT)
TRANSCRIPTS_DIR = DATA_ROOT / "transcriptions"
SUPERSEDED_DIR = TRANSCRIPTS_DIR / "_superseded"
RAW_DATA_DIR = DATA_ROOT / "raw-data"
MANIFEST = RAW_DATA_DIR / "manifest.csv"
OTEL_DIR = DATA_ROOT / "logs" / "otel"
# The spec's speed requirement is RTF < 1 on the user's host; a shared CI runner sets a looser bound (ci.yml, e2e job).
# Every live check on the real-time factor reads this one value.
MAX_RTF = float(os.environ.get("VI_LIVE_MAX_RTF") or "1.0")

_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")  # Compose's own rule for project names


def _project(value: str | None) -> str | None:
    if value and not _PROJECT_NAME.fullmatch(value):
        raise ValueError(f"VI_LIVE_COMPOSE_PROJECT {value!r} is not a Compose project name")
    return value or None


def _paths(value: str) -> list[str]:
    """Compose file arguments: each one an existing file, so none can be read as a `docker compose` option."""
    paths = value.split(os.pathsep)
    for path in paths:
        if path.startswith("-") or not (REPO_ROOT / path).is_file():
            raise ValueError(f"{path!r} is not a file (relative to the repository root)")
    return paths


COMPOSE_PROJECT = _project(os.environ.get("VI_LIVE_COMPOSE_PROJECT"))
COMPOSE_FILES = _paths(os.environ.get("VI_LIVE_COMPOSE_FILES") or "deploy/compose.yaml")
# This suite never reads the env files; a missing one skips the compose checks (`compose_unavailable_reason`).
ENV_FILES = (os.environ.get("VI_LIVE_COMPOSE_ENV_FILES") or ".env").split(os.pathsep)

LIVE_PROJECT = "voiceintake"  # the project name in deploy/compose.yaml
WRITE_FLAGS = ("--pending", "--recording", "--outdated")  # the `vi transcribe` options that queue work


def is_throwaway(project: str | None, flag: str | None) -> bool:
    """Fail closed: a throwaway stack needs both the marker `throwaway-stack.sh env` exports and a Compose
    project that is set and is not the live one (the script also refuses `voiceintake_*` as live)."""
    return (
        flag == "1" and project is not None and project != LIVE_PROJECT and not project.startswith(LIVE_PROJECT + "_")
    )


THROWAWAY = is_throwaway(COMPOSE_PROJECT, os.environ.get("VI_LIVE_THROWAWAY"))


def check_vi_args(args: tuple[str, ...] | list[str], throwaway: bool) -> str | None:
    """A reason to refuse `vi ARGS`, or None. `vi transcribe` with `--pending`, `--recording` or `--outdated` (also
    `--recording=ID`) can queue work, so the live suite runs it on throwaway stacks only."""
    if throwaway or not args or args[0] != "transcribe":
        return None
    for arg in args[1:]:
        flag = arg.partition("=")[0]
        if flag in WRITE_FLAGS:
            return (
                f"refusing `vi {' '.join(args)}`: {flag} can queue work and the live suite never runs a write-capable "
                "command on the live stack (throwaway stacks only: VI_LIVE_THROWAWAY=1 and a Compose project other "
                f"than {LIVE_PROJECT!r}, both set by `deploy/throwaway-stack.sh env`)"
            )
    return None


ELIGIBLE_STATUSES = ("verified", "archived")  # the recordings the worker transcribes

# Container-side folder -> the host folder behind the bind mount in deploy/compose.yaml.
_CONTAINER_ROOTS = {
    "/app/transcriptions": TRANSCRIPTS_DIR,
    "/app/raw-data": RAW_DATA_DIR,
    "/app/logs": DATA_ROOT / "logs",
}

# Lines the tests add for the end-of-run summary (see `pytest_terminal_summary` in conftest.py).
SUMMARY: list[str] = []


def host_path(raw: str) -> Path:
    """The host file behind a path the API reports: a container path (`/app/...`) or one relative to the data root
    (the backfill stores `transcriptions/_superseded/...`); the data root is the repository unless VI_LIVE_DATA_ROOT
    names another folder."""
    for prefix, root in _CONTAINER_ROOTS.items():
        if raw == prefix or raw.startswith(prefix + "/"):
            return root / raw[len(prefix) :].lstrip("/")
    path = Path(raw)
    return path if path.is_absolute() else DATA_ROOT / path


@dataclass(frozen=True)
class Case:
    """One transcript with its recording, both as the API returns them (RecordingDetail, TranscriptDetail)."""

    recording: dict[str, Any]
    transcript: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.recording["original_name"])

    @property
    def recording_id(self) -> str:
        return str(self.recording["id"])

    @property
    def transcript_id(self) -> str:
        return str(self.transcript["id"])

    @property
    def status(self) -> str:
        return str(self.transcript["status"])

    @property
    def trace_id(self) -> str | None:
        return self.transcript.get("trace_id")


@dataclass(frozen=True)
class Stack:
    """A snapshot of the API taken once per run."""

    config: dict[str, Any]
    stats: dict[str, Any]
    recordings: tuple[dict[str, Any], ...]  # RecordingDetail rows
    cases: tuple[Case, ...]  # every transcript of every recording

    @property
    def eligible(self) -> list[dict[str, Any]]:
        return [r for r in self.recordings if r["status"] in ELIGIBLE_STATUSES]

    def with_status(self, status: str) -> list[Case]:
        return [c for c in self.cases if c.status == status]

    def case(self, transcript_id: str) -> Case:
        return next(c for c in self.cases if c.transcript_id == transcript_id)


@dataclass(frozen=True)
class Unavailable:
    """The API could not be snapshotted. `skip`: nothing listens (skip the suite); else it answered badly (fail)."""

    reason: str
    skip: bool


def _get(client: httpx.Client, path: str) -> Any:
    response = client.get(path)
    response.raise_for_status()
    return response.json()


@functools.cache
def snapshot() -> Stack | Unavailable:
    """Read the recordings, their transcripts, stats and config from the API (cached for the run)."""
    try:
        with httpx.Client(base_url=API_URL, timeout=20) as client:
            client.get("/api/health", timeout=3)  # reachability probe; a 503 still means the API is up
            config = _get(client, "/api/config")
            stats = _get(client, "/api/stats")
            listed: list[dict[str, Any]] = []
            while True:
                page = _get(client, f"/api/recordings?limit=500&offset={len(listed)}")
                listed += page["items"]
                if not page["items"] or len(listed) >= page["total"]:
                    break
            recordings = [_get(client, f"/api/recordings/{row['id']}") for row in listed]
            cases = [
                Case(rec, _get(client, f"/api/transcripts/{summary['id']}"))
                for rec in recordings
                for summary in rec["transcripts"]
            ]
    except httpx.TransportError as exc:
        return Unavailable(f"the API at {API_URL} is unreachable (set VI_LIVE_API): {exc!r}", skip=True)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return Unavailable(f"the API at {API_URL} is up but answered unexpectedly: {exc!r}", skip=False)
    return Stack(config=config, stats=stats, recordings=tuple(recordings), cases=tuple(cases))


def live_selected(config: pytest.Config) -> bool:
    """True only when the marker expression selects `live` (`make test-live`); the default run and `-m slow` never
    touch the network at collection time."""
    expr = config.option.markexpr or ""
    return "live" in expr and "not live" not in expr


# --------------------------------------------------------------------------------------------- docker compose


def docker_binary() -> str | None:
    return shutil.which("docker")


def compose_unavailable_reason() -> str | None:
    if docker_binary() is None:
        return "docker is not on PATH"
    for env_file in ENV_FILES:
        if env_file.startswith("-") or not (REPO_ROOT / env_file).is_file():
            return f"{env_file} is missing (compose needs it; this suite does not read it)"
    return None


def compose(*args: str, timeout: float = 90) -> subprocess.CompletedProcess[str]:
    """`docker compose [-p PROJECT] -f FILES --env-file ENVFILES ARGS` from the repo root (see VI_LIVE_* above)."""
    docker = docker_binary()
    assert docker is not None  # noqa: S101 -- callers go through the `compose_ready` fixture, which skips without docker
    # The argv below: no shell, and the VI_LIVE_* values are checked at import (project name pattern, existing files).
    return subprocess.run(  # noqa: S603 -- fixed docker arguments; the test supplies only `vi` flags and UUIDs
        [  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- argv list, no shell; VI_LIVE_* checked  # noqa: E501 -- rule id
            docker,
            "compose",
            *(["-p", COMPOSE_PROJECT] if COMPOSE_PROJECT else []),
            *[arg for f in COMPOSE_FILES for arg in ("-f", f)],
            *[arg for f in ENV_FILES for arg in ("--env-file", f)],
            *args,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def docker_inspect(container: str, template: str) -> str:
    docker = docker_binary()
    assert docker is not None  # noqa: S101 -- same as `compose`
    proc = subprocess.run(  # noqa: S603 -- fixed docker arguments; `container` comes from `compose ps -q`
        [docker, "inspect", "-f", template, container],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"docker inspect {container} failed: {proc.stderr.strip()}"
    return proc.stdout.strip()


def container_id(service: str, *profiles: str) -> str:
    """The container id of a compose service ('' when it has none)."""
    flags = [arg for profile in profiles for arg in ("--profile", profile)]
    proc = compose(*flags, "ps", "-q", service)
    assert proc.returncode == 0, f"docker compose ps {service} failed: {proc.stderr.strip()}"
    return proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
