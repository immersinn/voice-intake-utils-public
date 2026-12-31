# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: every registered recording went through transcription (UAT M2 step 2)."""

import csv
from collections import Counter

import pytest

from .stack import MANIFEST, Stack

pytestmark = pytest.mark.live

# Stages a recording with a finished transcript can be in. Tag jobs wait until M3, so today they all read `tagging`.
POST_TRANSCRIPTION = ("transcribed", "tagging", "tagged", "reviewed", "discarded")


def test_every_registered_recording_has_exactly_one_done_transcript(stack: Stack) -> None:
    problems = []
    for rec in stack.eligible:
        done = [t for t in rec["transcripts"] if t["status"] == "done"]
        if len(done) != 1:
            statuses = [f"v{t['version']} {t['status']}" for t in rec["transcripts"]]
            problems.append(f"{rec['original_name']}: {len(done)} done transcripts (transcripts: {statuses or 'none'})")
        elif rec["done_transcript_id"] != done[0]["id"]:
            problems.append(
                f"{rec['original_name']}: done_transcript_id {rec['done_transcript_id']} != {done[0]['id']}"
            )
    assert stack.eligible, "the API lists no verified or archived recording"
    assert not problems, "recordings without exactly one done transcript:\n  " + "\n  ".join(problems)


def test_nothing_failed(stack: Stack) -> None:
    stages = stack.stats["pipeline_stages"]
    assert stages["failed"] == 0, (
        f"stats.pipeline_stages.failed = {stages['failed']}, error codes {stack.stats['error_codes']}"
    )
    assert stack.stats["transfer_states"]["failed"] == 0, f"transfer_states: {stack.stats['transfer_states']}"
    problems = []
    for rec in stack.recordings:
        job = rec["latest_job"]
        if rec["pipeline_stage"] == "failed" or rec["error_code"] or (job and job["status"] == "failed"):
            problems.append(
                f"{rec['original_name']}: stage {rec['pipeline_stage']}, error {rec['error_code']}, latest job {job}"
            )
    assert not problems, "failed recordings:\n  " + "\n  ".join(problems)


def test_stage_counts_agree_with_the_recordings(stack: Stack) -> None:
    stats = stack.stats["pipeline_stages"]
    by_row = Counter(rec["pipeline_stage"] for rec in stack.recordings)
    differing = {
        s: (stats.get(s, 0), by_row.get(s, 0))
        for s in stats.keys() | by_row.keys()
        if stats.get(s, 0) != by_row.get(s, 0)
    }
    assert not differing, f"stage: (GET /api/stats, recording rows) differ for {differing}"

    transcribed = [rec for rec in stack.recordings if rec["done_transcript_id"]]
    behind = [
        rec["original_name"] + f" ({rec['pipeline_stage']})"
        for rec in transcribed
        if rec["pipeline_stage"] not in POST_TRANSCRIPTION
    ]
    assert not behind, f"recordings with a done transcript still before or outside the tagging stages: {behind}"
    past = sum(stats[s] for s in POST_TRANSCRIPTION)
    assert past == len(transcribed), (
        f"{past} recordings are at {POST_TRANSCRIPTION} but {len(transcribed)} have a done transcript: {stats}"
    )
    waiting = stats["transferred"] + stats["transcribing"]
    assert waiting == 0, f"{waiting} recording(s) still waiting for or in transcription: {stats}"


def test_recording_count_matches_the_manifest(stack: Stack) -> None:
    assert MANIFEST.is_file(), f"{MANIFEST} is missing"
    with MANIFEST.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))  # the header row is not a row
    names = {rec["id"]: rec["original_name"] for rec in stack.recordings}
    in_manifest = {row["recording_id"]: row["original_name"] for row in rows}
    missing = sorted(name for rid, name in names.items() if rid not in in_manifest)
    extra = sorted(name for rid, name in in_manifest.items() if rid not in names)
    assert not missing and not extra, (
        f"manifest.csv ({len(rows)} rows) and the API ({len(names)} recordings) differ: "
        f"not in the manifest {missing}, not in the API {extra}"
    )
    assert len(rows) == len(names), f"manifest.csv has {len(rows)} rows, the API {len(names)} recordings"
