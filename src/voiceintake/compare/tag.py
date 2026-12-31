# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare tag RUN` (task 7.1; spec `downstream-signals`, design D16, rows 73 to 76).

Would each model's transcript have led the tagger to the category the reviewer chose? For every sampled recording whose
current assignment comes from a review of a baseline-transcript suggestion, each model's excerpt is classified
`--repeats` times, one call after another, with the reviewed suggestion's classifier version. The graph is the
production one (`voiceintake.tagging`); the chat model comes from `make_chat_model`, the one place that changes if the
tagger moves to its own container. Nothing is written to the database, `instrument_langchain()` is not called, and
`tags.jsonl` and `tags-summary.json` hold ids, numbers and enum values only (ADR-0014, ADR-0016). This module imports
no compare-extra library (it runs in the `cli` service).

Labels: a (model, recording) pair gets the category id more than half of its successful repeats gave, else `split`
(no majority), `new` (the majority proposed a new category) or `failed` (no repeat succeeded). Each recording entry of
`tags-summary.json` carries `failed_repeats`, the number of failed repeats of each model's pair. A `failed` pair counts
in `pairs_failed` and the repeat counts and is left out of every figure (agreement, differs from baseline, confidence
to target) and of the noise floor. Each model's figures, overall and per method, carry `recordings`, the number of
non-failed pairs they cover; `differs_from_baseline` is null for the baseline and when nothing was compared with it.

A failed repeat has `error_code` `llm_unavailable`, `invalid_output` or `provider_error` (an exception from the
provider: a langchain `ModelError` or one with an HTTP status; its type name is not even kept) and no label; the run
goes on. Two recordings in a row whose every call ended in `provider_error` or `llm_unavailable`, or every call of the
run, stop it (`provider_failing`, design rows 83 and 84); a recording with a success or an `invalid_output` (about one
excerpt, not the provider) resets the count, so one excerpt or one recording the provider refuses fails only its own
pairs, unless it is the run's only eligible recording.
Any other exception (a code error) is not a failed repeat: it ends the run as an unexpected error. A completed call's
tokens are kept only when the graph reports them (`llm_unavailable`, `invalid_output`); a `provider_error` repeat
records none.

Skip reasons of a recording: `no_review`, `discarded`, `review_on_other_transcript`, `no_input_hash`, `input_mismatch`
(the production input does not rebuild) and `baseline_copy_mismatch` (the baseline's hypothesis copy is missing,
unusable or not the production transcript's text).

Exit codes: 0 done (also a dry run); 1 a completed run with a failed repeat, a pair without a usable hypothesis or a
recording skipped as `input_mismatch` or `baseline_copy_mismatch` (files written); 2 a refusal or a stop, with no
output written (unusable run files, a changed classifier schema, an unsupported provider or unknown model, rejected
credentials, `provider_failing`; the calls made before it may have been paid for), or an unexpected error, which leaves
`tags-summary.json` as it was: it is written after `tags.jsonl` and holds its sha256 (`tags_sha256`), so a
`tags.jsonl` written by a run that then failed no longer matches it (design row 83).
"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from langchain.chat_models import init_chat_model
from langchain_core.exceptions import ModelError, ModelNotFoundError
from langchain_core.language_models import BaseChatModel
from pydantic import ValidationError

from voiceintake.compare.errors import (
    BASELINE_COPY_MISMATCH,
    CLASSIFIER_UNAVAILABLE,
    EXIT_OK,
    EXIT_SOME_FAILED,
    EXIT_USAGE,
    INPUT_MISMATCH,
    INVALID_OUTPUT,
    LLM_AUTH_FAILED,
    LLM_UNAVAILABLE,
    NO_HYPOTHESIS,
    PROVIDER_ERROR,
    PROVIDER_FAILING,
    CompareError,
)
from voiceintake.compare.evaluate import _load_run, _models
from voiceintake.compare.manifest import write_text_atomic
from voiceintake.compare.sample import read_only_session
from voiceintake.compare.tag_input import NEW_LABEL, Plan, Source, plan_recordings, read_pair_text
from voiceintake.config import Settings, get_settings
from voiceintake.db.models import RESERVED_NAMES
from voiceintake.db.session import get_session_factory
from voiceintake.tagging.errors import InvalidOutput, LlmAuthError, LlmUnavailable
from voiceintake.tagging.graph import Classifier, ClassifierInput, build_classifier, is_auth_error
from voiceintake.worker.tag import ANTHROPIC, LLM_MAX_TOKENS

SCHEMA_VERSION = 2  # 2: `tags_sha256` (design row 83)
TAGS_FILE = "tags.jsonl"
SUMMARY_FILE = "tags-summary.json"
DEFAULT_REPEATS = 3
SPLIT = "split"  # a label: no label has a majority of the successful repeats
FAILED = "failed"  # a label: no repeat of the pair succeeded
PROVIDER_ERRORS_IN_A_ROW = 2  # recordings in a row whose every call ended in `provider_error` or `llm_unavailable`
PROVIDER_TROUBLE = (PROVIDER_ERROR, LLM_UNAVAILABLE)
METHODS = ("single", "bulk")


@dataclass
class Call:
    """One (model, recording, repeat) classification: a label and numbers, or an error code and no label."""

    model: str
    recording_id: str
    repeat: int
    error_code: str | None = None
    category_id: str | None = None
    category_version: int | None = None
    confidence: float | None = None
    bucket: str | None = None
    proposed_new: bool = False
    repair_attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    alternatives: list[dict[str, Any]] = field(default_factory=list)

    @property
    def label(self) -> str | None:
        if self.error_code is not None:
            return None
        return NEW_LABEL if self.proposed_new else self.category_id

    def to_json(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "recording_id": self.recording_id,
            "repeat": self.repeat,
            "status": "failed" if self.error_code else "tagged",
            "error_code": self.error_code,
            "category_id": self.category_id,
            "category_version": self.category_version,
            "confidence": self.confidence,
            "bucket": self.bucket,
            "proposed_new": self.proposed_new,
            "repair_attempts": self.repair_attempts,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "alternatives": self.alternatives,
        }


@dataclass
class TagResult:
    exit_code: int
    summary: dict[str, Any]
    dry_run: bool
    calls: list[Call] = field(default_factory=list)


def make_chat_model(provider: str, model: str, settings: Settings) -> BaseChatModel:
    """The chat model of a stored classifier version, through LangChain only (ADR-0014) and without client-side retries
    (the graph owns those). The one factory of the comparison code: only this function changes if the tagger moves."""
    options: dict[str, Any] = {"max_retries": 0, "max_tokens": LLM_MAX_TOKENS}
    if provider == ANTHROPIC and settings.ANTHROPIC_API_KEY is not None:
        options["api_key"] = settings.ANTHROPIC_API_KEY.get_secret_value()
    return init_chat_model(model, model_provider=provider, **options)


def _classifier(settings: Settings, source: Source, cache: dict[tuple[str, str], Classifier]) -> Classifier:
    key = (source.provider, source.model)
    if key not in cache:
        try:
            chat = make_chat_model(source.provider, source.model, settings)
        except Exception as exc:  # an unknown provider, or a client that refuses to start
            code = LLM_AUTH_FAILED if is_auth_error(exc) else CLASSIFIER_UNAVAILABLE
            raise CompareError(
                code, f"cannot build the chat model {source.provider}:{source.model} ({type(exc).__name__})"
            ) from None
        cache[key] = build_classifier(
            chat,
            max_repairs=settings.TAG_MAX_REPAIRS,
            transport_retries=settings.LLM_TRANSPORT_RETRIES,
            t_high=settings.TAG_T_HIGH,
        )
    return cache[key]


def _status_code(exc: BaseException) -> int | None:
    """The HTTP status an exception carries (`status_code`, else `response.status_code`); mirrors the reading in
    `voiceintake.tagging.graph`, whose helper is private."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _is_provider_error(exc: BaseException) -> bool:
    """An error that comes from the provider: langchain's model errors (a 400, a refusal, a context overflow, rate
    limits and the like all derive from `ModelError`) or any exception that carries an HTTP status."""
    return isinstance(exc, ModelError) or _status_code(exc) is not None


def _call(classifier: Classifier, source: Source, model: str, rid: str, repeat: int, text: str) -> Call:
    inp = ClassifierInput(
        transcript_text=text,
        folder_hint=source.folder_hint,
        categories=list(source.options),
        existing_names=set(source.existing_names),
        reserved_names=RESERVED_NAMES,
        n_chars=source.n_chars,
        provider=source.provider,
        model=source.model,
        prompt_template=source.prompt_template,
    )
    try:
        result = classifier.run(inp)
    except LlmAuthError:
        raise CompareError(LLM_AUTH_FAILED, "the LLM credentials are missing or were rejected") from None
    except LlmUnavailable as exc:
        return Call(model, rid, repeat, LLM_UNAVAILABLE, input_tokens=exc.input_tokens, output_tokens=exc.output_tokens)
    except InvalidOutput as exc:
        return Call(
            model,
            rid,
            repeat,
            INVALID_OUTPUT,
            repair_attempts=exc.repair_attempts,
            input_tokens=exc.input_tokens,
            output_tokens=exc.output_tokens,
        )
    except ModelNotFoundError:
        raise CompareError(
            CLASSIFIER_UNAVAILABLE, f"the provider does not know the model {source.provider}:{source.model}"
        ) from None
    except Exception as exc:
        if not _is_provider_error(exc):
            raise  # a code error is not a failed repeat: the run ends as an unexpected error
        return Call(model, rid, repeat, PROVIDER_ERROR)  # fails this repeat only; its type name is not kept
    return Call(
        model,
        rid,
        repeat,
        category_id=str(result.best_category_id),
        category_version=result.best_category_version,
        confidence=result.confidence,
        bucket=result.bucket,
        proposed_new=result.proposed_category is not None,
        repair_attempts=result.repair_attempts,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        alternatives=result.alternatives,
    )


def majority(labels: list[str | None]) -> str:
    """The label more than half of the successful repeats gave, else `split`; `failed` when none succeeded (a failed
    repeat gives no label)."""
    counts = Counter(label for label in labels if label is not None)
    if not counts:
        return FAILED
    label, count = counts.most_common(1)[0]
    return label if count * 2 > sum(counts.values()) else SPLIT


def _target_label(plan: Plan) -> str | None:
    return NEW_LABEL if plan.target_is_new else plan.target_category_id


def _target_confidence(plan: Plan, call: Call) -> float:
    """The confidence the call gave the target category as best or alternative, 0 when it lists neither."""
    if call.category_id == plan.target_category_id:
        return call.confidence or 0.0
    for alt in call.alternatives:
        if alt["category_id"] == plan.target_category_id:
            return float(alt["confidence"])
    return 0.0


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


@dataclass
class _Entry:
    plan: Plan
    label: str
    calls: list[Call]


def _figures(all_entries: list[_Entry], baseline: dict[str, str], is_baseline: bool) -> dict[str, Any]:
    entries = [e for e in all_entries if e.label != FAILED]  # a pair whose every repeat failed has no figures
    agreed = sum(1 for e in entries if e.label == _target_label(e.plan))
    compared = [e for e in entries if e.plan.recording_id in baseline]
    differs = sum(1 for e in compared if e.label != baseline[e.plan.recording_id] or e.label == SPLIT)
    confidences = [
        _target_confidence(e.plan, c)
        for e in entries
        if not e.plan.target_is_new
        for c in e.calls
        if c.error_code is None
    ]
    return {
        "recordings": len(entries),
        "agreement_rate": _rate(agreed, len(entries)),
        "differs_from_baseline": None if is_baseline or not compared else differs,
        "mean_target_confidence": sum(confidences) / len(confidences) if confidences else None,
    }


def _model_summary(
    key: str, entries: list[_Entry], calls: list[Call], skipped: int, baseline: dict[str, str], is_baseline: bool
) -> dict[str, Any]:
    failed = [c for c in calls if c.error_code is not None]
    return {
        "pairs_tagged": sum(1 for e in entries if any(c.error_code is None for c in e.calls)),
        "pairs_failed": sum(1 for e in entries if all(c.error_code is not None for c in e.calls)),
        "pairs_skipped": skipped,
        "repeats_tagged": len(calls) - len(failed),
        "repeats_failed": len(failed),
        "input_tokens": sum(c.input_tokens for c in calls),
        "output_tokens": sum(c.output_tokens for c in calls),
        "figures": _figures(entries, baseline, is_baseline),
        "by_method": {
            method: _figures([e for e in entries if e.plan.method == method], baseline, is_baseline)
            for method in METHODS
        },
    }


def _noise_floor(plans: list[Plan], calls: list[Call], baseline_key: str, repeats: int) -> dict[str, Any]:
    by_recording: dict[str, list[str]] = {}
    for call in calls:
        if call.model == baseline_key and call.label is not None:
            by_recording.setdefault(call.recording_id, []).append(call.label)
    stored = {p.recording_id: p.source.stored_label for p in plans if p.source}
    comparable = [labels for labels in by_recording.values() if len(labels) >= 2]  # noqa: PLR2004 -- needs a pair
    disagreeing = sum(1 for labels in comparable if len(set(labels)) > 1)
    repeat_labels = [(rid, label) for rid, labels in by_recording.items() for label in labels]
    off_stored = sum(1 for rid, label in repeat_labels if label != stored[rid])
    return {
        "repeats": repeats,
        "baseline_repeat_disagreement": _rate(disagreeing, len(comparable)) if repeats > 1 else None,
        "baseline_recordings_compared": len(comparable) if repeats > 1 else 0,
        "baseline_vs_stored_disagreement": _rate(off_stored, len(repeat_labels)),
        "baseline_repeats_compared": len(repeat_labels),
    }


def _tags_text(calls: list[Call]) -> str:
    return "".join(json.dumps(c.to_json()) + "\n" for c in calls)


def _write_outputs(run_dir: Path, tags_text: str, summary: dict[str, Any]) -> None:
    """`tags.jsonl` first, then `tags-summary.json`, each written whole and renamed over the earlier file (design
    row 83). Both texts are built before the first rename, so only a failure during the writes (a disk error or an
    interrupt) can split them. The summary holds the sha256 of the `tags.jsonl` it belongs to: if the summary's write
    fails after `tags.jsonl` was replaced, an earlier schema 2 summary's `tags_sha256` no longer matches it, and a
    reader can tell; an earlier schema 1 summary has no hash to compare."""
    summary_text = json.dumps(summary, indent=2) + "\n"
    write_text_atomic(run_dir / TAGS_FILE, tags_text)
    write_text_atomic(run_dir / SUMMARY_FILE, summary_text)


def _provider_supported(provider: str) -> bool:
    """Whether `init_chat_model` knows the provider, asked through that public factory with a placeholder model name:
    an unsupported provider is refused before anything is built, while a supported one fails later (no key) or builds a
    client that makes no call."""
    if not provider.strip():
        return False
    try:
        init_chat_model("provider-check", model_provider=provider, max_retries=0)
    except ValidationError:  # the client class was found and refused its options
        return True
    except ValueError, ImportError:  # no such provider, or its package is missing (decided by type, not by text)
        return False
    except Exception:  # noqa: BLE001 -- the provider was found; the client refused to start (for example no key)
        return True
    return True


def _with_baseline_copy_checked(run_dir: Path, manifest: dict[str, Any], baseline_key: str, plan: Plan) -> Plan:
    """The baseline is tagged from its hypothesis copy, but the reviewed hash was rebuilt from the production
    transcript: the copy must hold the same text, else the recording is `baseline_copy_mismatch` (also when the copy
    is missing or unusable)."""
    if plan.source is None:
        return plan
    text = read_pair_text(run_dir, manifest, baseline_key, baseline_key, plan.recording_id)
    return plan if text == plan.source.transcript_text else Plan(plan.recording_id, BASELINE_COPY_MISMATCH)


def execute_tag(settings: Settings, run_id: str, *, repeats: int = DEFAULT_REPEATS, dry_run: bool = False) -> TagResult:
    """Tag one run. Raises `CompareError` (exit 2) with nothing written when the run files are unusable, the classifier
    schema changed, the model or provider is unknown, a model key is not a folder name, the credentials fail, or two
    recordings in a row, or every call of the run, fail with `provider_error` / `llm_unavailable` (`provider_failing`);
    a code error (any other exception) propagates and leaves `tags-summary.json` alone. A failed repeat, a failed pair
    or one recording the provider refuses for every model does not stop the run, unless it is the only eligible one
    (design rows 81, 83 to 85)."""
    run_dir, recording_ids, manifest = _load_run(settings, run_id)
    keys, _families = _models(manifest)  # refuses a key that is not a folder name (`manifest_invalid`)
    baseline_key = keys[0]
    with get_session_factory(settings.database_url)() as session:
        try:
            plans = plan_recordings(read_only_session(session), settings, recording_ids)
        finally:
            session.rollback()
    plans = [_with_baseline_copy_checked(run_dir, manifest, baseline_key, p) for p in plans]
    eligible = [p for p in plans if p.source is not None]
    if dry_run:  # the real run finds this when it builds the client; the dry run asks the factory without a key
        for provider in sorted({p.source.provider for p in eligible if p.source}):
            if not _provider_supported(provider):
                raise CompareError(CLASSIFIER_UNAVAILABLE, f"the chat model provider {provider} is not supported")
    texts: dict[tuple[str, str], str | None] = {
        (key, p.recording_id): read_pair_text(run_dir, manifest, key, baseline_key, p.recording_id)
        for p in eligible
        for key in keys
    }
    skipped_pairs = Counter(key for (key, _rid), text in texts.items() if text is None)
    planned = sum(1 for text in texts.values() if text is not None) * repeats

    calls: list[Call] = []
    if not dry_run:
        cache: dict[tuple[str, str], Classifier] = {}
        # every distinct (provider, model) is built before the first (paid) call; an eligible recording always has
        # its baseline text, so each of them is used
        for source in {(p.source.provider, p.source.model): p.source for p in eligible if p.source}.values():
            _classifier(settings, source, cache)
        in_a_row = 0
        for plan in eligible:
            source = plan.source
            assert source is not None  # noqa: S101 -- narrowing: `eligible` holds plans with a source
            classifier = _classifier(settings, source, cache)
            recording_calls = [  # one call after another (row 76)
                _call(classifier, source, key, plan.recording_id, repeat, text)
                for key in keys
                if (text := texts[(key, plan.recording_id)]) is not None
                for repeat in range(1, repeats + 1)
            ]
            calls.extend(recording_calls)
            # a recording counts when every call of every model failed at the provider (design row 83): one excerpt,
            # or one recording whose content the provider refuses, fails only its own pairs
            in_a_row = in_a_row + 1 if all(c.error_code in PROVIDER_TROUBLE for c in recording_calls) else 0
            if in_a_row >= PROVIDER_ERRORS_IN_A_ROW:
                raise CompareError(
                    PROVIDER_FAILING,
                    f"{in_a_row} recordings in a row failed with provider errors after {len(calls)} calls; the run "
                    "was stopped and no output was written",
                )
        if calls and all(c.error_code in PROVIDER_TROUBLE for c in calls):  # fewer recordings than the stop needs
            raise CompareError(
                PROVIDER_FAILING,
                f"every one of the {len(calls)} calls failed with provider errors; no output was written",
            )

    tags_text = _tags_text(calls)
    summary = _summary(run_id, repeats, keys, plans, texts, skipped_pairs, calls, planned)
    if not dry_run:  # a dry run writes no tags.jsonl, so there is nothing to hash
        summary["tags_sha256"] = hashlib.sha256(tags_text.encode("utf-8")).hexdigest()
    skipped = summary["counts"]["skipped"]
    failed = (
        skipped.get(INPUT_MISMATCH, 0) > 0
        or skipped.get(BASELINE_COPY_MISMATCH, 0) > 0
        or sum(skipped_pairs.values()) > 0
        or any(c.error_code for c in calls)
    )
    if not dry_run:
        _write_outputs(run_dir, tags_text, summary)
    return TagResult(EXIT_SOME_FAILED if failed and not dry_run else EXIT_OK, summary, dry_run, calls)


def _summary(
    run_id: str,
    repeats: int,
    keys: list[str],
    plans: list[Plan],
    texts: dict[tuple[str, str], str | None],
    skipped_pairs: Counter[str],
    calls: list[Call],
    planned: int,
) -> dict[str, Any]:
    baseline_key = keys[0]
    eligible = [p for p in plans if p.source is not None]
    labels: dict[str, dict[str, str]] = {key: {} for key in keys}
    entries: dict[str, list[_Entry]] = {key: [] for key in keys}
    for key in keys:
        for plan in eligible:
            mine = [c for c in calls if c.model == key and c.recording_id == plan.recording_id]
            if mine:
                label = majority([c.label for c in mine])
                labels[key][plan.recording_id] = label
                entries[key].append(_Entry(plan, label, mine))
    per_model = {
        key: _model_summary(
            key,
            entries[key],
            [c for c in calls if c.model == key],
            skipped_pairs[key],
            {rid: label for rid, label in labels[baseline_key].items() if label != FAILED},
            key == baseline_key,
        )
        for key in keys
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "computed_at": datetime.now(UTC).isoformat(),
        "repeats": repeats,
        "baseline_key": baseline_key,
        "models": keys,
        "counts": {
            "recordings": len(plans),
            "eligible": len(eligible),
            "skipped": dict(Counter(p.reason for p in plans if p.reason)),
            "skipped_pairs": {NO_HYPOTHESIS: sum(skipped_pairs.values())},
            "planned_calls": planned,
            "calls": len(calls),
            "failed_repeats": sum(1 for c in calls if c.error_code),
        },
        "input_tokens": sum(c.input_tokens for c in calls),
        "output_tokens": sum(c.output_tokens for c in calls),
        "classifier_versions": sorted({p.source.classifier_version_id for p in eligible if p.source}),
        "recordings": [
            {
                "recording_id": p.recording_id,
                "status": p.reason or "eligible",
                "review_action": p.action,
                "review_method": p.method,
                "target": None
                if p.source is None
                else {
                    "category_id": p.target_category_id,
                    "category_version": p.target_category_version,
                    "proposes_new_category": p.target_is_new,
                },
                "labels": {key: labels[key][p.recording_id] for key in keys if p.recording_id in labels[key]},
                "failed_repeats": {
                    key: sum(1 for c in calls if c.model == key and c.recording_id == p.recording_id and c.error_code)
                    for key in keys
                    if p.recording_id in labels[key]
                },
                "no_hypothesis": [key for key in keys if p.source is not None and texts[(key, p.recording_id)] is None],
            }
            for p in plans
        ],
        "models_summary": per_model,
        "noise_floor": _noise_floor(plans, calls, baseline_key, repeats),
    }


def _fmt(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.3f}"


def tag_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
    repeats: Annotated[int, typer.Option("--repeats", min=1, help="Classifications per model and recording.")] = (
        DEFAULT_REPEATS
    ),
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Count eligible recordings and planned calls only.")
    ] = False,
) -> None:
    """Re-tag each model's transcript with the reviewed suggestion's classifier and compare it with the review."""
    try:
        result = execute_tag(get_settings(), run, repeats=repeats, dry_run=dry_run)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    except Exception as exc:  # the message of a provider or file error can echo the request: print the type only
        # the summary is written last, so it is never updated by a failed run; tags.jsonl may be (design row 83)
        typer.echo(f"tag failed unexpectedly ({type(exc).__name__}); {SUMMARY_FILE} was not updated", err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    counts = result.summary["counts"]
    typer.echo(f"tag {run}: {counts['eligible']} eligible of {counts['recordings']} recordings")
    for reason, number in sorted(counts["skipped"].items()):
        typer.echo(f"skipped {reason}: {number}")
    if counts["skipped_pairs"][NO_HYPOTHESIS]:
        typer.echo(f"skipped pairs {NO_HYPOTHESIS}: {counts['skipped_pairs'][NO_HYPOTHESIS]}")
    if result.dry_run:
        typer.echo(f"dry run: {counts['planned_calls']} planned calls for {repeats} repeats; nothing written")
        return
    summary = result.summary
    typer.echo(f"calls: {counts['calls']} ({counts['failed_repeats']} failed repeats)")
    typer.echo(f"tokens: {summary['input_tokens']} in, {summary['output_tokens']} out")
    floor = summary["noise_floor"]
    typer.echo(
        f"noise floor: baseline repeat disagreement {_fmt(floor['baseline_repeat_disagreement'])}, "
        f"baseline vs stored suggestion {_fmt(floor['baseline_vs_stored_disagreement'])}"
    )
    raise typer.Exit(code=result.exit_code)
