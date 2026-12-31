# SPDX-License-Identifier: AGPL-3.0-or-later
"""What `vi compare tag` reads: who is eligible, and the classifier input rebuilt from stored rows (spec
`downstream-signals`, design D16, rows 73 to 76).

Everything here reads: the database inside a read-only transaction and the run's files. The rebuild uses the production
functions of `voiceintake.tagging` (ADR-0015) and never reads the transcript's `.md` file. This module imports no
compare-extra library (it runs in the production image). Nothing it raises holds transcript text; `Source` carries the
production transcript's text (hidden from its repr) so the command can check that the baseline's hypothesis copy is the
same text the reviewed suggestion was made from, and no output file holds it.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceintake.compare import manifest as mf
from voiceintake.compare import paths
from voiceintake.compare.errors import INPUT_MISMATCH, NO_INPUT_HASH, SCHEMA_VERSION_CHANGED, CompareError
from voiceintake.compare.evaluate import _read_hyp
from voiceintake.compare.sample import _latest_done, baseline_identity
from voiceintake.config import Settings
from voiceintake.db.enums import ReviewAction
from voiceintake.db.models import Category, ClassifierVersion, Recording, Review, TagSuggestion
from voiceintake.tagging.prompt import assign_keys, category_snapshot, input_sha256, render_messages, transcript_text
from voiceintake.tagging.schema import SCHEMA_VERSION, CategoryOption
from voiceintake.transcript_files import TranscriptFileError, read_transcript_text

# Why a sampled recording is not tagged. `no_input_hash` and `input_mismatch` are in `errors` (error codes too).
NO_REVIEW = "no_review"
DISCARDED = "discarded"
REVIEW_ON_OTHER_TRANSCRIPT = "review_on_other_transcript"

NEW_LABEL = "new"  # a label: the tagger proposed a new category
SNAPSHOT_FIELDS = ("key", "category_id", "version", "name", "kind", "description")


@dataclass(frozen=True)
class Source:
    """The reviewed suggestion's classifier version and what the model call needs besides the excerpt."""

    classifier_version_id: str
    provider: str
    model: str
    prompt_template: str
    n_chars: int
    options: tuple[CategoryOption, ...]
    folder_hint: str | None
    existing_names: frozenset[str]
    stored_label: str  # the stored suggestion's best category id, or NEW_LABEL when it proposed one
    transcript_text: str = field(repr=False)  # the production transcript's text: the baseline copy must equal it


@dataclass(frozen=True)
class Plan:
    """One sampled recording: `reason` is None when it is eligible (then `source` is set)."""

    recording_id: str
    reason: str | None
    action: str | None = None
    method: str | None = None
    target_category_id: str | None = None
    target_category_version: int | None = None
    target_is_new: bool = False
    source: Source | None = None


class _SnapshotInvalid(ValueError):
    pass


def parse_snapshot(snapshot: Any) -> tuple[CategoryOption, ...]:
    """The stored `category_snapshot` as options; `_SnapshotInvalid` when it is not a non-empty list of full entries."""
    if not isinstance(snapshot, list) or not snapshot:
        raise _SnapshotInvalid("category_snapshot is not a non-empty list")
    options: list[CategoryOption] = []
    for entry in snapshot:
        if not isinstance(entry, dict) or any(field not in entry for field in SNAPSHOT_FIELDS):
            raise _SnapshotInvalid("a category_snapshot entry is malformed")
        version = entry["version"]
        texts = (entry["key"], entry["category_id"], entry["name"], entry["kind"], entry["description"])
        if not all(isinstance(t, str) for t in texts) or not isinstance(version, int) or isinstance(version, bool):
            raise _SnapshotInvalid("a category_snapshot entry is malformed")
        try:
            category_id = uuid.UUID(entry["category_id"])
        except ValueError:
            raise _SnapshotInvalid("a category_snapshot entry is malformed") from None
        options.append(CategoryOption(category_id, version, entry["name"], entry["kind"], entry["description"]))
    # the graph sorts by id and numbers C1..Cn itself; a snapshot it would number differently cannot be rebuilt
    if category_snapshot(assign_keys(sorted(options, key=lambda c: str(c.id)))) != snapshot:
        raise _SnapshotInvalid("category_snapshot is not in the classifier's canonical order")
    return tuple(options)


def rebuild_hash(version: ClassifierVersion, folder_hint: str | None, text: str) -> str:
    """The `input_sha256` of the first model call of `version` on `text`, from the stored template and snapshot."""
    messages = render_messages(version.prompt_template, version.n_chars, version.category_snapshot, folder_hint, text)
    return input_sha256(messages)


def _label(suggestion: TagSuggestion) -> str:
    return NEW_LABEL if suggestion.proposed_category else str(suggestion.best_category_id)


def _skip(recording_id: uuid.UUID, reason: str) -> Plan:
    return Plan(str(recording_id), reason)


def plan_recording(
    session: Session, settings: Settings, recording_id: uuid.UUID, done: Mapping[uuid.UUID, Any]
) -> Plan:
    """Eligibility of one sampled recording and, when eligible, what its classification needs.

    `done` is `sample._latest_done`. Raises `CompareError` `schema_version_changed` (exit 2) when the reviewed
    suggestion's classifier version is not on the current schema.
    """
    recording = session.get(Recording, recording_id)
    if recording is None:
        return _skip(recording_id, NO_REVIEW)
    if recording.discarded_at is not None:
        return _skip(recording_id, DISCARDED)
    review = session.get(Review, recording.assigned_review_id) if recording.assigned_review_id else None
    if review is None or review.undone_at is not None or review.action == ReviewAction.discard.value:
        return _skip(recording_id, NO_REVIEW)
    suggestion = session.get_one(TagSuggestion, review.suggestion_id)
    name, version_name = baseline_identity()
    baseline = done.get(recording_id)
    if (
        baseline is None
        or (baseline.model_name, baseline.model_version) != (name, version_name)
        or suggestion.transcript_id != baseline.id
    ):
        return _skip(recording_id, REVIEW_ON_OTHER_TRANSCRIPT)
    if not suggestion.input_sha256:
        return _skip(recording_id, NO_INPUT_HASH)
    version = session.get_one(ClassifierVersion, suggestion.classifier_version_id)
    if version.schema_version != SCHEMA_VERSION:
        raise CompareError(
            SCHEMA_VERSION_CHANGED,
            f"classifier version {version.id} has schema version {version.schema_version}, "
            f"the current classifier schema is {SCHEMA_VERSION}",
        )
    try:
        options = parse_snapshot(version.category_snapshot)
        text = read_transcript_text(settings.TRANSCRIPTS_DIR, baseline.json_path)
        rebuilt = rebuild_hash(version, recording.source_folder, text)
    except _SnapshotInvalid, TranscriptFileError, ValueError, KeyError:
        return _skip(recording_id, INPUT_MISMATCH)
    if rebuilt != suggestion.input_sha256:
        return _skip(recording_id, INPUT_MISMATCH)
    # row 73: the names the tagger knew at the time, so a category a later accept_new created is not a duplicate
    names = frozenset(
        n.lower() for n in session.scalars(select(Category.name).where(Category.created_at <= suggestion.created_at))
    )
    source = Source(
        classifier_version_id=str(version.id),
        provider=version.provider,
        model=version.model,
        prompt_template=version.prompt_template,
        n_chars=version.n_chars,
        options=options,
        folder_hint=recording.source_folder,
        existing_names=names,
        stored_label=_label(suggestion),
        transcript_text=text,
    )
    new = review.action == ReviewAction.accept_new.value
    return Plan(
        str(recording_id),
        None,
        action=review.action,
        method=review.method,
        target_category_id=None if new or review.final_category_id is None else str(review.final_category_id),
        target_category_version=None if new else review.final_category_version,
        target_is_new=new,
        source=source,
    )


def plan_recordings(session: Session, settings: Settings, recording_ids: Sequence[str]) -> list[Plan]:
    done = _latest_done(session)
    return [plan_recording(session, settings, uuid.UUID(rid), done) for rid in recording_ids]


def read_pair_text(
    run_dir: Path, manifest: Mapping[str, Any], model_key: str, baseline_key: str, recording_id: str
) -> str | None:
    """The excerpt source of one (model, recording) pair, or None when the pair has no usable hypothesis.

    A candidate's pair must be `done` in `run.json`; the baseline is not in `pairs`, only its hypothesis file counts.
    """
    if model_key != baseline_key:
        per_model = (manifest.get("pairs") or {}).get(model_key)
        pair = per_model.get(recording_id) if isinstance(per_model, dict) else None
        if not isinstance(pair, dict) or pair.get("status") != mf.DONE:
            return None
    # a key or a link leading out of hyp/<key>/ is not read
    path = paths.checked_hyp_path(run_dir, model_key, recording_id)
    if path is None:
        return None
    hyp = _read_hyp(path)
    if hyp is None or not all(isinstance(segment, dict) for segment in hyp["segments"]):
        return None
    return transcript_text(hyp)
