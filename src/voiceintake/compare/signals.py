# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare signals RUN`: pipeline signals per production transcript model (design D15, D16).

It runs in the `cli` service. It reads the database inside one read-only transaction and writes only
`comparisons/<run_id>/signals.json`, atomically (temp file, then rename). The file is text-free (ADR-0016): ids, model
names and versions, counts, rates and enum values; no transcript text, note, category name or description. This module
imports no compare-extra library (torch, transformers, faster-whisper).

Layout of `signals.json` (`schema_version` 1)::

    {"schema_version": 1, "run_id": "<uuid>", "created_at": "<iso>",
     "transcripts_without_model_name": <n>,            # counted once, in no group
     "groups": [                                        # sorted by (model_name, model_version)
       {"model_name": "...", "model_version": "..." | null,
        "transcription": {"transcripts": n, "failed": n, "failure_rate": x,
                          "rtf_rows": n, "rtf_median": x | null, "rtf_p90": x | null},
        "tagging": {"suggestions": n, "buckets": {"high": {"count": n, "share": x | null}, "low": ..., "new": ...},
                    "mean_confidence": x | null, "repaired": n, "repaired_share": x | null},
        "review": {"reviews": n, "discards": n, "discard_rate": x | null, "override_rate": x | null,
                   "transcript_issue_rate": x | null,
                   "by_bucket": {"high": {"reviews": n, "overrides": n, "override_rate": x | null}, ...},
                   "by_method": {"single": {...}, "bulk": {...}}}}]}

Counting: a transcript counts when `done`, `superseded` or `failed`. Rows whose `engine` or `model_name` is `fake` are
left out of every figure. A suggestion and its reviews belong to the group of the transcript the suggestion
was made from.
Reviews with `undone_at` set count in no review figure. `reviews` is the live review count; the override rate is the
share of `change` and `reject_new` among live non-discard reviews (its `reviews` in `by_bucket` and `by_method` are the
non-discard ones). Rates are null, not zero, when their denominator is zero. The real-time factor percentiles use linear
interpolation between the closest ranks (the "type 7" method of numpy's default), so they are deterministic.
"""

import math
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceintake.compare import paths
from voiceintake.compare.errors import NO_COMPARISONS_DIR, RUN_NOT_FOUND, CompareError
from voiceintake.compare.manifest import write_json_atomic
from voiceintake.compare.sample import FAKE, read_only_session
from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import Bucket, ReviewAction, ReviewMethod, TranscriptStatus
from voiceintake.db.models import Review, TagSuggestion, Transcript
from voiceintake.db.session import get_session_factory

SCHEMA_VERSION = 1
SIGNALS_FILE = "signals.json"
COUNTED = (TranscriptStatus.done.value, TranscriptStatus.superseded.value, TranscriptStatus.failed.value)
OVERRIDES = (ReviewAction.change.value, ReviewAction.reject_new.value)
GroupKey = tuple[str, str | None]


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def percentile(values: list[float], q: float) -> float | None:
    """The `q` quantile (0 to 1) by linear interpolation between closest ranks; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low, high = math.floor(pos), math.ceil(pos)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _transcription(rows: list[Transcript]) -> dict[str, Any]:
    failed = sum(1 for t in rows if t.status == TranscriptStatus.failed.value)
    rtfs = [t.rtf for t in rows if t.rtf is not None]
    return {
        "transcripts": len(rows),
        "failed": failed,
        "failure_rate": _rate(failed, len(rows)),
        "rtf_rows": len(rtfs),
        "rtf_median": percentile(rtfs, 0.5),
        "rtf_p90": percentile(rtfs, 0.9),
    }


def _tagging(rows: list[TagSuggestion]) -> dict[str, Any]:
    confidences = [s.confidence for s in rows if s.confidence is not None]
    repaired = sum(1 for s in rows if s.repair_attempts >= 1)
    return {
        "suggestions": len(rows),
        "buckets": {
            b.value: {
                "count": (n := sum(1 for s in rows if s.bucket == b.value)),
                "share": _rate(n, len(rows)),
            }
            for b in Bucket
        },
        "mean_confidence": sum(confidences) / len(confidences) if confidences else None,
        "repaired": repaired,
        "repaired_share": _rate(repaired, len(rows)),
    }


def _overrides(pairs: list[tuple[TagSuggestion, Review]]) -> dict[str, Any]:
    """`pairs` are live, non-discard reviews with their suggestions."""
    overrides = sum(1 for _, r in pairs if r.action in OVERRIDES)
    return {"reviews": len(pairs), "overrides": overrides, "override_rate": _rate(overrides, len(pairs))}


def _review(pairs: list[tuple[TagSuggestion, Review]]) -> dict[str, Any]:
    """`pairs` are the group's reviews with `undone_at` null, with the suggestion each decided."""
    discards = sum(1 for _, r in pairs if r.action == ReviewAction.discard.value)
    kept = [(s, r) for s, r in pairs if r.action != ReviewAction.discard.value]
    issues = sum(1 for _, r in pairs if r.transcript_issue)
    return {
        "reviews": len(pairs),
        "discards": discards,
        "discard_rate": _rate(discards, len(pairs)),
        "override_rate": _overrides(kept)["override_rate"],
        "transcript_issue_rate": _rate(issues, len(pairs)),
        "by_bucket": {b.value: _overrides([p for p in kept if p[0].bucket == b.value]) for b in Bucket},
        "by_method": {m.value: _overrides([p for p in kept if p[1].method == m.value]) for m in ReviewMethod},
    }


def compute_signals(session: Session, run_id: str) -> dict[str, Any]:
    """The `signals.json` content. Expects a session in a read-only transaction (`read_only_session`)."""
    transcripts = session.scalars(
        select(Transcript).where(
            Transcript.status.in_(COUNTED),
            Transcript.engine.is_distinct_from(FAKE),
            Transcript.model_name.is_distinct_from(FAKE),
        )
    ).all()
    by_group: dict[GroupKey, list[Transcript]] = defaultdict(list)
    group_of: dict[uuid.UUID, GroupKey] = {}
    without_name = 0
    for t in transcripts:
        if t.model_name is None:
            without_name += 1
            continue
        key = (t.model_name, t.model_version)
        by_group[key].append(t)
        group_of[t.id] = key
    suggestions: dict[GroupKey, list[TagSuggestion]] = defaultdict(list)
    reviews: dict[GroupKey, list[tuple[TagSuggestion, Review]]] = defaultdict(list)
    suggestion_group: dict[uuid.UUID, GroupKey] = {}
    for s in session.scalars(select(TagSuggestion).where(TagSuggestion.transcript_id.in_(list(group_of)))):
        suggestions[group_of[s.transcript_id]].append(s)
        suggestion_group[s.id] = group_of[s.transcript_id]
    by_id = {s.id: s for rows in suggestions.values() for s in rows}
    for r in session.scalars(select(Review).where(Review.undone_at.is_(None), Review.suggestion_id.in_(list(by_id)))):
        reviews[suggestion_group[r.suggestion_id]].append((by_id[r.suggestion_id], r))
    groups = [
        {
            "model_name": key[0],
            "model_version": key[1],
            "transcription": _transcription(by_group[key]),
            "tagging": _tagging(suggestions[key]),
            "review": _review(reviews[key]),
        }
        for key in sorted(by_group, key=lambda k: (k[0], k[1] or ""))
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "transcripts_without_model_name": without_name,
        "groups": groups,
    }


def run_signals(settings: Settings, run_id: uuid.UUID) -> Path:
    """Compute and write `signals.json` for a run; returns its path. Writes nothing when it raises."""
    root = paths.comparisons_root(settings.RAW_DATA_DIR)
    if not root.is_dir():
        raise CompareError(NO_COMPARISONS_DIR, f"the comparisons directory {root} does not exist (not mounted)")
    run_dir = paths.checked_run_dir(root, str(run_id))
    if run_dir is None:
        raise CompareError(RUN_NOT_FOUND, "the run folder is not inside the comparisons directory")
    if not (run_dir / paths.SAMPLE_FILE).is_file():
        raise CompareError(RUN_NOT_FOUND, f"no {paths.SAMPLE_FILE} in {run_dir}")
    with get_session_factory(settings.database_url)() as session:
        try:
            content = compute_signals(read_only_session(session), str(run_id))
        finally:
            session.rollback()
    target = run_dir / SIGNALS_FILE
    write_json_atomic(target, content)
    return target


def signals_command(
    run_id: Annotated[uuid.UUID, typer.Argument(help="The run whose folder receives signals.json.")],
) -> None:
    """Write the pipeline signals per production transcript model to comparisons/<run_id>/signals.json."""
    try:
        target = run_signals(get_settings(), run_id)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    typer.echo(f"signals: {target}")
