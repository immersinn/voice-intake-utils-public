# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: tagging, review and categories against the real data (UAT M3, gate task 9.5). Read-only.

Two groups, both in this file:

* Pre-review checks hold as soon as the `tag` jobs have run: every recording has a suggestion, the buckets agree with
  the confidence, the stored input hash rebuilds from the classifier version, the review queues add up, and the
  telemetry of the tag jobs is there without any transcript text in it.
* Post-review checks are meaningful only after the UAT decisions (accept, change, accept-new, discard) are made in the
  UI. While no review exists they skip with the reason.

The suite needs the stack rebuilt from the M3 branch. Against the M2 stack (no `/api/review/summary`) every test skips
with that reason and the run's summary says so; it never writes. Per-recording tests are parametrised from one API
snapshot, so a failure names the recording by its original file name.
"""

import functools
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from voiceintake.tagging.prompt import input_sha256, render_messages, transcript_text
from voiceintake.telemetry import ATTR_CLASSIFIER_VERSION, ATTR_LLM_MODEL, ATTR_RECORDING_ID

from .otel_files import (
    Probe,
    Telemetry,
    attributes,
    latest_worker_metrics,
    load_telemetry,
    metric_attribute_sets,
    scan_strings,
)
from .stack import OTEL_DIR, SUMMARY, Stack, host_path, live_selected, snapshot

pytestmark = pytest.mark.live

BUCKETS = ("high", "low", "new")
DONE_STAGES = ("tagged", "reviewed", "discarded")
TAG_ERROR_CODES = ("invalid_output", "llm_unavailable", "auth_error")
REVIEW_ACTIONS = ("accept", "change", "accept_new", "reject_new", "discard")
REVIEW_METHODS = ("single", "bulk")
DECISION_ATTRIBUTES = ("action", "bucket", "method", "transcript_issue")  # in sorted order, as the helper returns them
SHA256 = re.compile(r"[0-9a-f]{64}")
SLICE = 40  # a run of this many transcript characters in telemetry means content capture is on
NOTE_MIN = 12  # shorter notes could occur in telemetry by chance, so they are not searched for
GAUGE = "vi.review.pending"
DECISIONS = "vi.review.decisions"
M3_REQUIRED = "the stack must be rebuilt from the M3 branch (make compose-up)"


# ---------------------------------------------------------------------------------------------------- snapshot


@dataclass(frozen=True)
class Tagging:
    """What the M3 API says beyond the recordings of `Stack`: queues, categories and classifier versions."""

    summary: dict[str, Any]  # GET /review/summary
    stats: dict[str, Any]  # GET /stats, read after the summary
    pending: dict[str, list[dict[str, Any]]]  # bucket -> every pending item, all pages
    pending_totals: dict[str, int]  # bucket -> `total` of the item list
    categories: dict[str, dict[str, Any]]  # id -> CategoryRow
    classifier_versions: dict[str, dict[str, Any]]  # id -> ClassifierVersionRow


def _read(api: httpx.Client, path: str, **params: Any) -> Any:
    response = api.get(path, params=params)
    response.raise_for_status()
    return response.json()


def _pending_items(api: httpx.Client, bucket: str) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"bucket": bucket, "limit": 200}
        if cursor is not None:
            params["cursor"] = cursor
        page = _read(api, "/api/review/items", **params)
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items, int(page["total"])


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrise `rec_case` over the verified and archived recordings of the API, ids = original file names."""
    if "rec_case" not in metafunc.fixturenames:
        return
    snap = snapshot() if live_selected(metafunc.config) else None
    if isinstance(snap, Stack) and snap.eligible:
        recs = snap.eligible
        metafunc.parametrize("rec_case", [r["id"] for r in recs], ids=[r["original_name"] for r in recs], indirect=True)
    else:
        # default run (live deselected), API down or no recording: one placeholder; the fixtures skip or fail first
        metafunc.parametrize("rec_case", [None], ids=["unavailable"], indirect=True)


@pytest.fixture(scope="session")
def tagging(stack: Stack, api: httpx.Client) -> Tagging:
    """The M3 snapshot. Skips the whole file when the API has no M3 routes; fails when it serves only part of M3."""
    probe = api.get("/api/review/summary")
    if probe.status_code == 404:
        reason = f"the API has no M3 routes (GET /api/review/summary answered 404): {M3_REQUIRED}"
        SUMMARY.append(f"test_live_tagging.py: every test skipped, {reason}")
        pytest.skip(reason)
    try:
        probe.raise_for_status()
        stats = _read(api, "/api/stats")
        categories = _read(api, "/api/categories")["items"]
        versions = _read(api, "/api/classifier-versions", limit=500)["items"]
        pending = {bucket: _pending_items(api, bucket) for bucket in BUCKETS}
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        pytest.fail(f"the M3 API answered unexpectedly: {exc!r}", pytrace=False)
    for rec in stack.recordings:
        if "suggestions" not in rec or "reviews" not in rec:
            pytest.fail(
                f"{rec['original_name']}: the recording detail has no suggestions or reviews; {M3_REQUIRED}",
                pytrace=False,
            )
    fields = ("input_sha256", "classifier_version_id", "trace_id")
    old = [s for rec in stack.recordings for s in rec["suggestions"] if any(f not in s for f in fields)]
    if old or any("prompt_template" not in v for v in versions):
        pytest.fail(
            f"the API does not serve {fields} on suggestions or prompt_template on classifier versions; {M3_REQUIRED}",
            pytrace=False,
        )
    return Tagging(
        summary=probe.json(),
        stats=stats,
        pending={bucket: items for bucket, (items, _) in pending.items()},
        pending_totals={bucket: total for bucket, (_, total) in pending.items()},
        categories={c["id"]: c for c in categories},
        classifier_versions={v["id"]: v for v in versions},
    )


@pytest.fixture
def rec_case(request: pytest.FixtureRequest, stack: Stack, tagging: Tagging) -> dict[str, Any]:
    """One verified or archived recording as `GET /api/recordings/{id}` returns it."""
    recording_id = getattr(request, "param", None)
    if recording_id is None:
        if not stack.eligible:
            pytest.fail("the API lists no verified or archived recording", pytrace=False)
        pytest.skip("live parametrisation was not collected (run `make test-live`, i.e. `pytest -m live tests/live`)")
    return next(r for r in stack.recordings if r["id"] == recording_id)


@pytest.fixture(scope="session")
def reviews_made(stack: Stack, tagging: Tagging) -> list[dict[str, Any]]:
    """Every review of every recording; skips the test that asks while the user has not decided anything yet."""
    rows = [review for rec in stack.recordings for review in rec["reviews"]]
    if not rows:
        pytest.skip("no review exists yet: make the UAT decisions in the UI (/review), then run `make test-live` again")
    return rows


# ---------------------------------------------------------------------------------------------------- helpers


def _name(rec: dict[str, Any]) -> str:
    return str(rec["original_name"])


def _report(rec: dict[str, Any], what: str, problems: list[str]) -> None:
    assert not problems, f"{_name(rec)}: {what}:\n  " + "\n  ".join(problems)


def _suggestions(rec: dict[str, Any]) -> list[dict[str, Any]]:
    found = rec["suggestions"]
    if not found:
        pytest.skip(f"{_name(rec)} has no suggestion (the first test of this file reports that)")
    return found


@functools.cache
def _transcript_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _lookup(items: dict[str, dict[str, Any]], key: object) -> dict[str, Any] | None:
    return items.get(key) if isinstance(key, str) else None


def _origin(tagging: Tagging, category_id: str) -> str | None:
    category = tagging.categories.get(category_id)
    return category["origin"] if category else None


# ------------------------------------------------------------------------------------------------ pre-review


def test_recording_has_a_suggestion_for_its_done_transcript_and_no_failed_tag_job(rec_case: dict[str, Any]) -> None:
    problems = []
    done_id = rec_case["done_transcript_id"]
    if done_id is None:
        problems.append("no done transcript to tag")
    elif not any(s["transcript_id"] == done_id for s in rec_case["suggestions"]):
        statuses = [f"{s['status']} for transcript {s['transcript_id']}" for s in rec_case["suggestions"]]
        problems.append(f"no suggestion for the done transcript {done_id} (suggestions: {statuses or 'none'})")
    for event in rec_case["timeline"]:
        if event["event"] == "job_tag_failed":
            problems.append(f"failed tag job from {event['at']}: {event['error_code']}: {event['detail']}")
    _report(rec_case, "tagging", problems)


def test_recording_stage_is_tagged_reviewed_or_discarded(rec_case: dict[str, Any]) -> None:
    stage = rec_case["pipeline_stage"]
    assert stage in DONE_STAGES and not rec_case["error_code"], (
        f"{_name(rec_case)}: stage {stage!r} (expected one of {DONE_STAGES}), error {rec_case['error_code']!r}, "
        f"latest job {rec_case['latest_job']}"
    )


def test_stats_show_no_failed_recording_and_no_tagging_error_code(tagging: Tagging) -> None:
    stats = tagging.stats
    codes = {code: n for code, n in stats["error_codes"].items() if code in TAG_ERROR_CODES}
    assert stats["pipeline_stages"]["failed"] == 0, (
        f"stats.pipeline_stages.failed = {stats['pipeline_stages']['failed']}, error codes {stats['error_codes']}"
    )
    assert not codes, f"tagging error codes in GET /api/stats: {codes}"


def test_no_recording_has_more_than_one_pending_suggestion(stack: Stack, tagging: Tagging) -> None:
    """D4: a model switch re-tags the new text, and the one it replaces stops being pending (every recording, also
    the ones the cohort leaves out)."""
    many = [
        f"{_name(rec)}: {n} pending suggestions"
        for rec in stack.recordings
        if (n := sum(1 for s in rec["suggestions"] if s["status"] == "pending")) > 1
    ]
    assert not many, "recordings with more than one pending suggestion:\n  " + "\n  ".join(many)


def test_suggestion_bucket_follows_proposal_and_confidence(rec_case: dict[str, Any], stack: Stack) -> None:
    t_high = float(stack.config["TAG_T_HIGH"])
    problems = []
    for s in _suggestions(rec_case):
        confidence = s["confidence"]
        if not isinstance(confidence, int | float) or not 0 <= confidence <= 1:
            problems.append(f"suggestion {s['id']}: confidence {confidence!r} is not a number from 0 to 1")
            continue
        expected = "new" if s["proposed_category"] else ("high" if confidence >= t_high else "low")
        if s["bucket"] != expected:
            problems.append(
                f"suggestion {s['id']}: bucket {s['bucket']!r}, expected {expected!r} "
                f"(confidence {confidence}, TAG_T_HIGH {t_high}, proposal {'yes' if s['proposed_category'] else 'no'})"
            )
    _report(rec_case, "bucket", problems)


def test_suggestion_points_at_an_existing_category_version_and_classifier(
    rec_case: dict[str, Any], stack: Stack, tagging: Tagging
) -> None:
    provider, model = stack.config["LLM_PROVIDER"], stack.config["LLM_MODEL"]
    problems = []
    for s in _suggestions(rec_case):
        label = f"suggestion {s['id']}"
        category = _lookup(tagging.categories, s["best_category_id"])
        if category is None:
            problems.append(f"{label}: best category {s['best_category_id']} is not in GET /api/categories")
        elif (
            not isinstance(s["best_category_version"], int)
            or not 1 <= s["best_category_version"] <= category["version"]
        ):
            problems.append(
                f"{label}: best_category_version {s['best_category_version']!r} is not within 1..{category['version']} "
                f"(current version of {category['name']!r})"
            )
        digest = s["input_sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            problems.append(f"{label}: input_sha256 {digest!r} is not 64 hex characters")
        version = _lookup(tagging.classifier_versions, s["classifier_version_id"])
        if version is None:
            problems.append(
                f"{label}: classifier version {s['classifier_version_id']} is not in GET /api/classifier-versions"
            )
        elif (version["provider"], version["model"]) != (provider, model):
            problems.append(
                f"{label}: classifier version is {version['provider']}/{version['model']}, "
                f"config says {provider}/{model} (LLM_PROVIDER/LLM_MODEL)"
            )
    _report(rec_case, "suggestion references", problems)


def test_input_sha256_rebuilds_from_the_stored_classifier_version(
    rec_case: dict[str, Any], stack: Stack, tagging: Tagging
) -> None:
    """Round 11 Q3: the first-call messages are a pure function of the stored classifier version, the folder and the
    transcript, so an evaluation can rebuild them and must get the stored hash."""
    problems = []
    for s in _suggestions(rec_case):
        label = f"suggestion {s['id']}"
        version = _lookup(tagging.classifier_versions, s["classifier_version_id"])
        case = next((c for c in stack.cases if c.transcript_id == s["transcript_id"]), None)
        raw_path = case.transcript.get("json_path") if case else None
        path = host_path(raw_path) if raw_path else None
        if version is None or case is None or path is None or not path.is_file():
            problems.append(
                f"{label}: cannot rebuild (classifier version {'found' if version else 'missing'}, "
                f"transcript {'found' if case else 'missing'}, sidecar {path if path else 'unset'})"
            )
            continue
        text = transcript_text(_transcript_json(path))
        messages = render_messages(
            version["prompt_template"],
            version["n_chars"],
            version["category_snapshot"],
            rec_case["source_folder"],
            text,
        )
        rebuilt = input_sha256(messages)
        if rebuilt != s["input_sha256"]:
            problems.append(
                f"{label}: rebuilt {rebuilt}, stored {s['input_sha256']} (folder {rec_case['source_folder']!r})"
            )
    _report(rec_case, "input hash", problems)


def test_review_summary_pending_counts_equal_the_pending_items(stack: Stack, tagging: Tagging) -> None:
    on_recordings = Counter(
        s["bucket"] for rec in stack.recordings for s in rec["suggestions"] if s["status"] == "pending"
    )
    problems = []
    for bucket in BUCKETS:
        expected = tagging.summary["pending"][bucket]
        items = tagging.pending[bucket]
        counts = {
            "items listed": len(items),
            "items total": tagging.pending_totals[bucket],
            "GET /api/stats buckets": tagging.stats["buckets"][bucket],
            "pending suggestions on the recordings": on_recordings[bucket],
        }
        problems += [f"{bucket}: summary says {expected}, {what} {n}" for what, n in counts.items() if n != expected]
        wrong = [i["id"] for i in items if i["bucket"] != bucket or i["status"] != "pending"]
        if wrong:
            problems.append(f"{bucket}: items that are not pending in this bucket: {wrong}")
        if len({i["id"] for i in items}) != len(items):
            problems.append(f"{bucket}: an item is listed twice")
    assert not problems, "review queue counts differ:\n  " + "\n  ".join(problems)


# ------------------------------------------------------------------------------------------ pre-review telemetry


@pytest.fixture(scope="session")
def tag_telemetry(stack: Stack, tagging: Tagging) -> Telemetry:
    """The vi-worker spans of every suggestion's trace, parsed once from logs/otel/."""
    wanted = {s["trace_id"] for rec in stack.recordings for s in rec["suggestions"] if s["trace_id"]}
    if not wanted:
        return Telemetry({}, [], None, [])  # the tests report the missing trace ids
    return load_telemetry(OTEL_DIR, wanted, frozenset())


def test_tag_job_trace_has_a_tag_job_span_with_a_validate_span_below_it(
    rec_case: dict[str, Any], stack: Stack, tag_telemetry: Telemetry
) -> None:
    model = stack.config["LLM_MODEL"]
    problems: list[str] = []
    rotated: list[str] = []
    checked = 0
    for s in _suggestions(rec_case):
        label = f"suggestion {s['id']}"
        trace_id = s["trace_id"]
        if not trace_id:
            problems.append(f"{label}: no trace_id")
            continue
        spans = tag_telemetry.spans_by_trace.get(trace_id, [])
        if not spans:
            oldest = tag_telemetry.oldest_ns
            if oldest is not None and _timestamp(s["created_at"]).timestamp() * 1e9 < oldest:
                rotated.append(f"{label}: trace {trace_id} rotated out of logs/otel")
            else:
                files = [p.name for p in tag_telemetry.trace_files]
                problems.append(f"{label}: no vi-worker span for trace {trace_id} in {files}")
            continue
        checked += 1
        jobs = [span for span in spans if span.name == "tag.job"]
        if len(jobs) != 1:
            problems.append(f"{label}: {len(jobs)} tag.job spans in trace {trace_id}, expected 1")
            continue
        job = jobs[0]
        below = {span.name for span in tag_telemetry.descendants(trace_id, job)}
        if "tagging.validate" not in below:
            problems.append(f"{label}: no tagging.validate span below tag.job (found {sorted(below)})")
        for key, actual, expected in (
            (ATTR_RECORDING_ID, job.attrs.get(ATTR_RECORDING_ID), rec_case["id"]),
            (ATTR_CLASSIFIER_VERSION, job.attrs.get(ATTR_CLASSIFIER_VERSION), s["classifier_version_id"]),
            (ATTR_LLM_MODEL, job.attrs.get(ATTR_LLM_MODEL), model),
        ):
            if actual != expected:
                problems.append(f"{label}: tag.job {key} is {actual!r}, expected {expected!r}")
        if job.status_code == 2:
            problems.append(f"{label}: the tag.job span has an error status")
    _report(rec_case, "tag job telemetry", problems)
    if rotated and not checked:
        pytest.skip("; ".join(rotated))


def _probe_for_transcripts(texts: list[tuple[str, str]]) -> Probe:
    """Finds any run of `SLICE` characters of a transcript text in a string, and says which recording it came from.

    A telemetry string holding such a run also holds an aligned window of half that size (every second window start),
    so only those are looked up in the set of all half-size transcript windows; a hit is confirmed with the full runs.
    """
    half = SLICE // 2
    windows: set[str] = set()
    runs: dict[str, str] = {}
    for name, text in texts:
        windows.update(text[i : i + half] for i in range(len(text) - half + 1))
        for i in range(len(text) - SLICE + 1):
            runs.setdefault(text[i : i + SLICE], name)

    def find(text: str) -> str | None:
        for start in range(0, len(text) - half + 1, half):
            if text[start : start + half] not in windows:
                continue
            for first in range(max(0, start - half + 1), min(start, len(text) - SLICE) + 1):
                if (name := runs.get(text[first : first + SLICE])) is not None:
                    return name
        return None

    return Probe(SLICE, find)


def _notes(stack: Stack) -> list[str]:
    notes = (review.get("note") for rec in stack.recordings for review in rec["reviews"])
    return sorted({note.strip() for note in notes if note and len(note.strip()) >= NOTE_MIN})


@pytest.fixture(scope="session")
def otel_scan(stack: Stack, tagging: Tagging) -> dict[str, list[str]]:
    """One pass over everything under logs/otel/ for transcript text and for review note text.

    The probes find the text itself but report only a recording name or a place (file and line), never the text.
    """
    texts = []
    for case in stack.cases:
        raw_path = case.transcript.get("json_path")
        path = host_path(raw_path) if raw_path else None
        if path is not None and path.is_file():
            texts.append((case.name, transcript_text(_transcript_json(path))))
    probes: dict[str, Probe] = {}
    if any(len(text) >= SLICE for _, text in texts):
        probes["transcript"] = _probe_for_transcripts(texts)
    notes = _notes(stack)
    if notes:
        probes["note"] = Probe(
            min(len(n) for n in notes), lambda s: "a review note" if any(n in s for n in notes) else None
        )
    if not list(OTEL_DIR.rglob("*.jsonl")):
        pytest.fail(
            f"no *.jsonl under {OTEL_DIR}: nothing to scan (is the otel-collector writing logs/otel?)", pytrace=False
        )
    return scan_strings(OTEL_DIR, probes)


def test_content_capture_is_off_no_transcript_text_in_telemetry(otel_scan: dict[str, list[str]]) -> None:
    if "transcript" not in otel_scan:
        pytest.skip(f"no transcript sidecar with at least {SLICE} characters of text to look for")
    hits = otel_scan["transcript"]
    assert not hits, (
        f"{len(hits)} telemetry string(s) under logs/otel hold {SLICE}+ characters of transcript text "
        f"(TRACELOOP_TRACE_CONTENT should be false); first: {hits[:10]}"
    )


def test_review_pending_gauge_has_a_row_per_bucket(tagging: Tagging) -> None:
    metric = latest_worker_metrics(OTEL_DIR, (GAUGE,)).get(GAUGE)
    assert metric is not None, f"vi-worker never exported {GAUGE} to logs/otel/metrics*.jsonl"
    points = (metric.get("gauge") or metric.get("sum") or {}).get("dataPoints", [])
    seen = {attributes(p.get("attributes")).get("bucket") for p in points}
    missing = [bucket for bucket in BUCKETS if bucket not in seen]
    assert not missing, f"{GAUGE} has no row for bucket(s) {missing}; rows exist for {sorted(map(str, seen))}"


# ----------------------------------------------------------------------------------------------- post-review


def test_reviews_are_single_or_bulk_with_a_valid_final_category_version(
    rec_case: dict[str, Any], tagging: Tagging, reviews_made: list[dict[str, Any]]
) -> None:
    problems = []
    for review in rec_case["reviews"]:
        label = f"review {review['id']} ({review['action']})"
        if review["method"] not in REVIEW_METHODS:
            problems.append(f"{label}: method {review['method']!r} is not one of {REVIEW_METHODS}")
        if review["action"] not in REVIEW_ACTIONS:
            problems.append(f"{label}: action is not one of {REVIEW_ACTIONS}")
        final_id, final_version = review["final_category_id"], review["final_category_version"]
        if review["action"] == "discard":
            if final_id is not None or final_version is not None:
                problems.append(f"{label}: a discard has a final category ({final_id}, v{final_version})")
            continue
        category = _lookup(tagging.categories, final_id)
        if category is None:
            problems.append(f"{label}: final category {final_id} is not in GET /api/categories")
        elif not isinstance(final_version, int) or not 1 <= final_version <= category["version"]:
            problems.append(
                f"{label}: final_category_version {final_version!r} is not within 1..{category['version']} "
                f"(current version of {category['name']!r})"
            )
    _report(rec_case, "reviews", problems)


def test_assignment_equals_the_latest_review(rec_case: dict[str, Any], reviews_made: list[dict[str, Any]]) -> None:
    """The latest review decides: its final category and version are the assignment; after a discard there is none and
    the recording is `discarded` (or, if the user un-discarded it since, anything but `discarded`)."""
    assignment, stage = rec_case["assignment"], rec_case["pipeline_stage"]
    problems = []
    if not rec_case["reviews"]:
        if assignment is not None:
            problems.append(f"no review, but assigned to {assignment}")
    else:
        latest = max(rec_case["reviews"], key=lambda r: (_timestamp(r["reviewed_at"]), r["id"]))
        if latest["action"] == "discard":
            if assignment is not None:
                problems.append(f"latest review is a discard, but assigned to {assignment}")
            if (rec_case["discarded_at"] is not None) != (stage == "discarded"):
                problems.append(f"discarded_at is {rec_case['discarded_at']!r} but the stage is {stage!r}")
        elif assignment is None:
            problems.append(
                f"latest review ({latest['action']}) assigned {latest['final_category_name']!r}, assignment is null"
            )
        else:
            if (assignment["category_id"], assignment["category_version"]) != (
                latest["final_category_id"],
                latest["final_category_version"],
            ):
                problems.append(
                    f"assignment {assignment['category_name']!r} v{assignment['category_version']} differs from the "
                    f"latest review's {latest['final_category_name']!r} v{latest['final_category_version']}"
                )
            if rec_case["discarded_at"] is not None or stage not in ("reviewed", "tagged"):
                problems.append(
                    f"assigned, but discarded_at is {rec_case['discarded_at']!r} and the stage is {stage!r}"
                )
    _report(rec_case, "assignment", problems)


def test_an_undone_discard_leaves_a_pending_suggestion_or_an_active_tag_job(
    rec_case: dict[str, Any], reviews_made: list[dict[str, Any]]
) -> None:
    """Un-discard queues a re-tag (task 9.6): a recording whose latest review is a discard marked undone, and which is
    not discarded, has a pending suggestion or a tag job in flight (stage `tagging`), never the old stuck state."""
    latest = max(rec_case["reviews"], key=lambda r: (_timestamp(r["reviewed_at"]), r["id"]), default=None)
    if latest is None or latest["action"] != "discard" or latest["undone_at"] is None:
        pytest.skip(f"{_name(rec_case)} has no undone discard as its latest review")
    problems = []
    if rec_case["discarded_at"] is not None:
        problems.append(f"discarded_at is {rec_case['discarded_at']!r} although the discard was undone")
    elif rec_case["pending_suggestion_id"] is None and rec_case["pipeline_stage"] != "tagging":
        problems.append(
            f"no pending suggestion and no active tag job: stage {rec_case['pipeline_stage']!r}, "
            f"latest job {rec_case['latest_job']}"
        )
    _report(rec_case, "un-discarded recording", problems)


def test_suggested_categories_exist_only_through_accept_new(stack: Stack, tagging: Tagging) -> None:
    created = {
        r["final_category_id"] for rec in stack.recordings for r in rec["reviews"] if r["action"] == "accept_new"
    }
    suggested = {c["id"]: c["name"] for c in tagging.categories.values() if c["origin"] == "suggested"}
    if not created and not suggested:
        pytest.skip("no accept_new review yet and no category of origin `suggested`: nothing to check")
    problems = [
        f"category {name!r} ({cid}) has origin suggested but no accept_new review created it"
        for cid, name in suggested.items()
        if cid not in created
    ]
    problems += [
        f"accept_new review created category {cid}, whose origin is {_origin(tagging, cid)!r}"
        for cid in sorted(created, key=str)
        if cid not in suggested
    ]
    assert not problems, "categories of origin `suggested`:\n  " + "\n  ".join(problems)


def test_review_decisions_metric_has_exactly_the_four_attributes(
    stack: Stack, reviews_made: list[dict[str, Any]]
) -> None:
    by_service = metric_attribute_sets(OTEL_DIR, DECISIONS)
    exported = {attrs for sets in by_service.values() for attrs in sets}
    assert exported, (
        f"no {DECISIONS} row in logs/otel/metrics*.jsonl (the API exports every 10 s; is the collector running?)"
    )
    problems = []
    keys = {tuple(key for key, _ in attrs) for attrs in exported}
    if keys != {DECISION_ATTRIBUTES}:
        problems.append(f"attribute keys are {sorted(keys)}, expected exactly {DECISION_ATTRIBUTES}")
    bucket_of = {s["id"]: s["bucket"] for rec in stack.recordings for s in rec["suggestions"]}
    expected = {
        (
            ("action", r["action"]),
            ("bucket", bucket_of.get(r["suggestion_id"])),
            ("method", r["method"]),
            ("transcript_issue", "true" if r["transcript_issue"] else "false"),
        )
        for rec in stack.recordings
        for r in rec["reviews"]
    }
    missing = sorted(expected - exported, key=str)
    if missing:
        problems.append(f"reviews with no matching {DECISIONS} row (export lag or rotated files?): {missing}")
    assert not problems, f"{DECISIONS}:\n  " + "\n  ".join(problems)


def test_no_review_note_text_in_telemetry(otel_scan: dict[str, list[str]]) -> None:
    if "note" not in otel_scan:
        pytest.skip(
            f"no review note of at least {NOTE_MIN} characters yet: write one in the decision panel "
            "(UAT M3), then run `make test-live` again"
        )
    hits = otel_scan["note"]
    assert not hits, f"review note text found in {len(hits)} telemetry string(s) under logs/otel: {hits[:10]}"
