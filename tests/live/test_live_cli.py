# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: `vi transcribe` and `vi status` in the cli container (UAT M2 steps 2 and 7).

The suite runs no write-capable command on the live stack. `_vi` refuses a `vi transcribe` with `--pending`,
`--recording` or `--outdated` (`stack.check_vi_args`) unless the stack is a throwaway one (`stack.THROWAWAY`: the marker
`deploy/throwaway-stack.sh env` exports and a Compose project other than the live one). Throwaway-only tests (fixture
`throwaway_only`, skipped on the live stack): the pending sweep, the already-transcribed refusal, both flags, an unknown
recording. Read-only on both: no flag (exit 2), a mistyped option and `vi status`. After every command a fingerprint of
the stack must be unchanged.
"""

import re
from typing import Any

import httpx
import pytest

from .stack import THROWAWAY, Stack, check_vi_args, compose

pytestmark = pytest.mark.live

NIL_UUID = "00000000-0000-0000-0000-000000000000"


def _fingerprint(api: httpx.Client) -> dict[str, Any]:
    """Counts and latest jobs: what a `vi transcribe` that queued or changed something would alter."""
    stats = api.get("/api/stats").json()
    rows = api.get("/api/recordings", params={"limit": 500}).json()["items"]
    return {
        "stats": stats,
        "rows": {
            r["id"]: (
                r["pipeline_stage"],
                r["done_transcript_id"],
                (r["latest_job"]["id"], r["latest_job"]["status"]) if r["latest_job"] else None,
            )
            for r in rows
        },
    }


def _vi(api: httpx.Client, *args: str, changes_nothing: bool = True) -> tuple[int, str]:
    """Run `vi ARGS` in the cli container; (exit code, stdout + stderr). Also checks the stack did not change.
    Fails before running anything when ARGS could write and the stack is not a throwaway one."""
    refusal = check_vi_args(args, THROWAWAY)
    if refusal:
        pytest.fail(refusal, pytrace=False)
    before = _fingerprint(api)
    proc = compose("--profile", "tools", "run", "--rm", "-T", "cli", "vi", *args, timeout=120)
    output = proc.stdout + proc.stderr
    if changes_nothing:
        assert _fingerprint(api) == before, (
            f"`vi {' '.join(args)}` changed the stack (stats, stages or jobs):\n{output}"
        )
    return proc.returncode, output


def _flat(output: str) -> str:
    return re.sub(r"\s+", " ", output)


def _has_transcribe_job(rec: dict[str, Any]) -> bool:
    return bool(rec["done_transcript_id"]) or any(e["event"].startswith("job_transcribe_") for e in rec["timeline"])


def test_pending_sweep_queues_nothing(
    throwaway_only: None, compose_ready: None, api: httpx.Client, stack: Stack
) -> None:
    # Fresh from the API, not the collection-time snapshot: a recording registered since then would really be queued.
    rows = api.get("/api/recordings", params={"limit": 500}).raise_for_status().json()["items"]
    current = [api.get(f"/api/recordings/{row['id']}").raise_for_status().json() for row in rows]
    eligible = [r for r in current if r["transfer_state"] in {"verified", "archived"}]
    unqueued = [r["original_name"] for r in eligible if not _has_transcribe_job(r)]
    if unqueued:
        pytest.skip(f"`vi transcribe --pending` would queue {unqueued}; this suite never changes pipeline state")
    code, output = _vi(api, "transcribe", "--pending")
    assert code == 0, f"exit code {code}:\n{output}"
    assert "queued 0 recording(s) for transcription" in output, output


def test_recording_already_transcribed_exits_2(
    throwaway_only: None, compose_ready: None, api: httpx.Client, stack: Stack
) -> None:
    done = stack.with_status("done")
    assert done, "no done transcript to run against"
    # After a model switch `--recording` queues an outdated transcript (runbook step 4); only a current one is refused.
    # A throwaway stack is built from this checkout, so the identity its worker reports is the cli's current one.
    worker = api.get("/api/health").raise_for_status().json().get("worker") or {}
    identity = (worker.get("stt_model_name"), worker.get("stt_model_version"))
    if not all(identity):
        pytest.skip(f"/api/health reports no worker model identity ({identity}): cannot tell a current transcript")
    current = [
        c
        for c in done
        if c.recording["discarded_at"] is None
        and (c.transcript["model_name"], c.transcript["model_version"]) == identity
    ]
    if not current:
        pytest.skip("no done transcript is made by the worker's model: `vi transcribe --recording` would queue it")
    case = current[0]
    code, output = _vi(api, "transcribe", "--recording", case.recording_id)
    assert code == 2, f"{case.name}: exit code {code}, expected 2:\n{output}"
    assert f"recording {case.recording_id} is already transcribed" in output, f"{case.name}: {output}"


def test_neither_flag_exits_2(compose_ready: None, api: httpx.Client) -> None:
    code, output = _vi(api, "transcribe")
    assert code == 2, f"exit code {code}, expected 2:\n{output}"
    assert "give exactly one of --pending, --recording ID or --outdated" in output, output


def test_both_flags_exit_2(throwaway_only: None, compose_ready: None, api: httpx.Client, stack: Stack) -> None:
    code, output = _vi(api, "transcribe", "--pending", "--recording", stack.recordings[0]["id"])
    assert code == 2, f"exit code {code}, expected 2:\n{output}"
    assert "give exactly one of --pending, --recording ID or --outdated" in output, output


def test_unknown_recording_exits_1(throwaway_only: None, compose_ready: None, api: httpx.Client) -> None:
    code, output = _vi(api, "transcribe", "--recording", NIL_UUID)
    assert code == 1, f"exit code {code}, expected 1:\n{output}"
    assert f"recording {NIL_UUID} not found" in output, output


def test_mistyped_option_is_rejected_with_a_suggestion(compose_ready: None, api: httpx.Client) -> None:
    """The M2 UAT hit `No such option: --pendin`: the installed command exists and names the right flag."""
    code, output = _vi(api, "transcribe", "--pendin")
    flat = _flat(output)
    assert code == 2, f"exit code {code}, expected 2:\n{output}"
    assert "No such option" in flat and "--pending" in flat, output


def test_vi_status_agrees_with_the_api(compose_ready: None, api: httpx.Client, stack: Stack) -> None:
    code, output = _vi(api, "status")
    assert code == 0, f"exit code {code}:\n{output}"
    lines = output.splitlines()
    start = lines.index("Pipeline stages")
    printed: dict[str, int] = {}
    for line in lines[start + 1 :]:
        name, _, count = line.strip().partition(" ")
        if not count.strip().isdigit():
            break
        printed[name] = int(count)
    assert printed == stack.stats["pipeline_stages"], (
        f"vi status {printed}, GET /api/stats {stack.stats['pipeline_stages']}"
    )
    assert lines[lines.index("Failed recordings") + 1].strip() == "(none)", f"failed recordings listed:\n{output}"
