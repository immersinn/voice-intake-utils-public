# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tag job (task 7.6): claim, classify with the LangGraph classifier, store the suggestion (design D5, D11).

The graph runs outside any database transaction (a model call takes seconds, and repairs and transport retries can
stretch that), with the lease heartbeat running. The result is stored in one transaction that first locks the claim, so
a worker whose lease was reaped drops its result instead of writing a second suggestion.
"""

import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from opentelemetry.trace import Span, StatusCode
from sqlalchemy import func, null, select, update
from sqlalchemy.orm import Session, sessionmaker

from voiceintake import metrics
from voiceintake.config import Settings
from voiceintake.db.enums import Bucket, ErrorCode, JobKind, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import RESERVED_NAMES, Job, Recording, TagSuggestion, Transcript
from voiceintake.db.queue import (
    Heartbeat,
    StaleClaim,
    claim,
    complete,
    enqueue,
    fail,
    fail_or_requeue,
    lock_claim,
    requeue_for_current_transcript,
)
from voiceintake.tagging.categories import active_categories, category_names
from voiceintake.tagging.errors import InvalidOutput, LlmAuthError, LlmUnavailable
from voiceintake.tagging.graph import Classifier, ClassifierInput, build_classifier
from voiceintake.tagging.schema import CategoryOption, ClassificationResult
from voiceintake.tagging.versioning import get_or_create_classifier_version
from voiceintake.telemetry import (
    ATTR_CLASSIFIER_VERSION,
    ATTR_ERROR_CODE,
    ATTR_JOB_ID,
    ATTR_LLM_MODEL,
    ATTR_RECORDING_ID,
    ATTR_TRANSCRIPT_ID,
    current_trace_id,
    get_tracer,
)
from voiceintake.transcript_files import TranscriptFileError, TranscriptFileUnreadable, read_transcript_text

log = logging.getLogger(__name__)
SessionFactory = sessionmaker[Session]
ClassifierFactory = Callable[[Settings], Classifier]
# job id, attempts, recording id, transcript id (None: the recording's `done` transcript), claim token
Claimed = tuple[int, int, uuid.UUID, uuid.UUID | None, uuid.UUID]

ANTHROPIC = "anthropic"
FAKE = "fake"
# Explicit because the SDK refuses to send a request without it: the model's own default is so large that the SDK
# insists on streaming. The model keeps its default effort (user decision, design row 56); thinking (on by default for
# Claude Haiku 5.5) counts against this cap, so it leaves room for that on top of the short JSON answer.
LLM_MAX_TOKENS = 4096


def create_chat_model(settings: Settings) -> BaseChatModel:
    """The chat model for `LLM_PROVIDER` / `LLM_MODEL`, without client-side retries (the graph owns those)."""
    if settings.LLM_PROVIDER == FAKE:  # Settings has already checked VI_ALLOW_FAKES
        from voiceintake.stt.fake import load_fixtures
        from voiceintake.tagging.fake_llm import FixtureChatModel

        return FixtureChatModel(fixtures=load_fixtures(settings.FAKE_FIXTURES))
    options: dict[str, Any] = {"max_retries": 0, "max_tokens": LLM_MAX_TOKENS}
    if settings.LLM_PROVIDER == ANTHROPIC and settings.ANTHROPIC_API_KEY is not None:
        options["api_key"] = settings.ANTHROPIC_API_KEY.get_secret_value()
    return init_chat_model(settings.LLM_MODEL, model_provider=settings.LLM_PROVIDER, **options)


def create_classifier(settings: Settings) -> Classifier:
    """The compiled classifier graph around `create_chat_model`; build it once per thread."""
    return build_classifier(
        create_chat_model(settings),
        max_repairs=settings.TAG_MAX_REPAIRS,
        transport_retries=settings.LLM_TRANSPORT_RETRIES,
        t_high=settings.TAG_T_HIGH,
    )


class _JobFailure(Exception):
    """A tag job that cannot succeed as it is. `message` is safe for logs and `jobs.last_error`: it never holds
    transcript text."""

    def __init__(self, code: ErrorCode, message: str, *, retry: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retry = retry


@dataclass(frozen=True)
class _Work:
    transcript_id: uuid.UUID
    text: str  # read under the recording's share lock, so it is the text of `transcript_id` as committed
    folder_hint: str | None
    categories: list[CategoryOption]
    existing_names: set[str]


def _claim(factory: SessionFactory, settings: Settings) -> Claimed | None:
    with factory() as session:
        job = claim(session, JobKind.tag, lease_s=settings.JOB_LEASE_S)
        if job is None:
            return None
        if job.claim_token is None:  # pragma: no cover -- claim always assigns a token
            raise RuntimeError("claimed job has no claim token")
        return job.id, job.attempts, job.recording_id, job.transcript_id, job.claim_token


def _load(factory: SessionFactory, job: Claimed, transcripts_dir: Path) -> _Work | None:
    """Read what the classification needs. None: the recording is discarded, so the job is done with no work.

    The transcript row and its sidecar are read while the share lock on the recording is held: a re-transcription
    replaces the live files under `FOR UPDATE` on that row before it commits, so the text read here is that of a
    committed transcript and, if the switch rolls back, the old one (design rows 30 and 32)."""
    job_id, attempts, recording_id, transcript_id, claim_token = job
    with factory() as session:
        # FOR SHARE: an un-discard (FOR UPDATE on the recording) either waits for this job to finish as discarded,
        # and then queues a new one, or commits first and this job sees the recording un-discarded. The recording is
        # locked before the job row, the order of every writer that holds the recording and then queues a tag job (a
        # re-transcription switch, an un-discard); the opposite order deadlocks with them (Copilot on PR 52)
        recording = session.get_one(Recording, recording_id, with_for_update={"read": True})
        job_row = lock_claim(session, job_id, attempts, claim_token)
        trace_id = current_trace_id()
        if trace_id is not None:
            session.execute(update(Job).where(Job.id == job_id).values(trace_id=trace_id))
        if recording.discarded_at is not None:
            complete(session, job_id, attempts, claim_token)
            session.commit()
            return None
        transcript = session.get(Transcript, transcript_id) if transcript_id is not None else None
        if transcript is None or transcript.status != TranscriptStatus.done.value:
            # a job that names a replaced transcript (requeued, reclaimed or retried after a re-transcription switch
            # that could only re-point queued jobs) tags the recording's current `done` one (design row 30)
            transcript = session.scalars(
                select(Transcript).where(
                    Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.done.value
                )
            ).one_or_none()
            if transcript is not None and transcript_id is not None:
                job_row.transcript_id = transcript.id
        if transcript is None:
            raise _JobFailure(ErrorCode.io_error, f"recording {recording_id} has no done transcript to tag")
        categories = [
            CategoryOption(c.id, c.version, c.name, c.kind, c.description) for c in active_categories(session)
        ]
        if not categories:
            raise _JobFailure(ErrorCode.invalid_output, "no active category to classify against")
        text = _read_text(transcripts_dir, transcript.json_path)
        work = _Work(transcript.id, text, recording.source_folder, categories, category_names(session))
        session.commit()
        return work


def _missing_key(settings: Settings) -> bool:
    if settings.LLM_PROVIDER != ANTHROPIC:
        return False  # other providers have their own credentials; the first call finds out
    key = settings.ANTHROPIC_API_KEY
    return key is None or not key.get_secret_value().strip()


def _read_text(transcripts_dir: Path, json_path: str | None) -> str:
    """The transcript text; a file that cannot be used is an `io_error`, retried only when the read itself failed."""
    try:
        return read_transcript_text(transcripts_dir, json_path)
    except TranscriptFileUnreadable as exc:
        raise _JobFailure(ErrorCode.io_error, str(exc), retry=True) from exc
    except TranscriptFileError as exc:
        raise _JobFailure(ErrorCode.io_error, str(exc)) from None


def _describe(exc: BaseException) -> str:
    """Type and HTTP status of a provider error, never its message (it could echo part of the request)."""
    status = getattr(exc, "status_code", None)
    return type(exc).__name__ + (f" (HTTP {status})" if isinstance(status, int) else "")


def _classify(classifier: Classifier, settings: Settings, work: _Work, text: str) -> tuple[ClassificationResult, float]:
    """Run the graph; returns the result and the milliseconds it took (repairs and transport retries included)."""
    inp = ClassifierInput(
        transcript_text=text,
        folder_hint=work.folder_hint,
        categories=work.categories,
        existing_names=work.existing_names,
        reserved_names=RESERVED_NAMES,
        n_chars=settings.TAG_N_CHARS,
        provider=settings.LLM_PROVIDER,
        model=settings.LLM_MODEL,
    )
    started = time.monotonic()
    try:
        result = classifier.run(inp)
    except InvalidOutput, LlmUnavailable, LlmAuthError:
        raise
    except Exception as exc:
        # a provider error that retrying cannot fix (a 400, a refusal): no usable output, no job-level retry
        raise _JobFailure(ErrorCode.invalid_output, f"the classifier failed: {_describe(exc)}") from None
    return result, (time.monotonic() - started) * 1000


def _store(factory: SessionFactory, job: Claimed, work: _Work, result: ClassificationResult) -> uuid.UUID | None:
    """Supersede the recording's pending suggestions, insert the new one and finish the job, in one transaction.

    Returns the classifier version id; None if nothing was stored (the recording was discarded, or the transcript was
    replaced, while the model ran).
    """
    job_id, attempts, recording_id, _, claim_token = job
    with factory() as session:
        # a share lock: a discard that commits after this waits for us, one that committed before is seen here. It
        # comes before the job row and the suggestion below, the order the review API and a re-transcription switch
        # lock them in as well (recording, then job or suggestion); the opposite order deadlocks with them
        discarded_at = session.scalar(
            select(Recording.discarded_at).where(Recording.id == recording_id).with_for_update(read=True)
        )
        # then the job row: a reaped worker must not write a suggestion; the reaper skips the locked row
        lock_claim(session, job_id, attempts, claim_token)
        if discarded_at is not None:
            complete(session, job_id, attempts, claim_token)
            session.commit()
            return None
        # the transcript may have been replaced by a re-transcription while the model ran (design row 16): store
        # nothing; the job being completed is the active one, so it goes first, then the recording's current `done`
        # transcript gets its own job (row 30)
        transcript_status = session.scalar(select(Transcript.status).where(Transcript.id == work.transcript_id))
        if transcript_status != TranscriptStatus.done.value:
            complete(session, job_id, attempts, claim_token)
            current = session.scalar(
                select(Transcript.id).where(
                    Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.done.value
                )
            )
            if current is not None:
                enqueue(session, JobKind.tag, recording_id, transcript_id=current)
            session.commit()
            return None
        version = get_or_create_classifier_version(
            session,
            provider=result.provider,
            model=result.model,
            prompt_template=result.prompt_template,
            n_chars=result.n_chars,
            schema_version=result.schema_version,
            category_snapshot=result.category_snapshot,
            fingerprint=result.fingerprint,
        )
        session.execute(
            update(TagSuggestion)
            .where(
                TagSuggestion.transcript_id.in_(select(Transcript.id).where(Transcript.recording_id == recording_id)),
                TagSuggestion.status == SuggestionStatus.pending.value,
            )
            .values(status=SuggestionStatus.superseded.value)
        )
        session.add(
            TagSuggestion(
                transcript_id=work.transcript_id,
                classifier_version_id=version.id,
                best_category_id=result.best_category_id,
                best_category_version=result.best_category_version,
                confidence=result.confidence,
                alternatives=result.alternatives,
                proposed_category=result.proposed_category if result.proposed_category is not None else null(),
                rationale=result.rationale,
                bucket=result.bucket,
                status=SuggestionStatus.pending.value,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                repair_attempts=result.repair_attempts,
                validation_log=result.validation_log,
                input_sha256=result.input_sha256,
                trace_id=current_trace_id(),
            )
        )
        complete(session, job_id, attempts, claim_token)
        session.commit()
        return version.id


def _repoint_failed(session: Session, job: Claimed) -> bool:
    """True if the failure was about a transcript a re-transcription has replaced: the job now names the recording's
    current `done` transcript and is queued afresh instead of failing, so the new transcript is tagged once (design
    row 30)."""
    job_id, attempts, recording_id, _, claim_token = job
    session.get_one(Recording, recording_id, with_for_update={"read": True})  # the recording first, then the job
    row = lock_claim(session, job_id, attempts, claim_token)
    return requeue_for_current_transcript(session, row, datetime.now(UTC))


def _record_failure(factory: SessionFactory, job: Claimed, code: ErrorCode, message: str, *, retry: bool) -> None:
    job_id, attempts, _, _, claim_token = job
    with factory() as session:
        if _repoint_failed(session, job):
            session.commit()
            return
        if retry:
            fail_or_requeue(session, job_id, attempts, code, message, claim_token=claim_token)
        else:
            fail(session, job_id, attempts, code, message, claim_token=claim_token)
        session.commit()
    metrics.jobs_failed.add(1, {"kind": JobKind.tag.value, "error_code": code.value})


def _count_tokens(model: str, input_tokens: int, output_tokens: int) -> None:
    metrics.tagging_tokens.add(input_tokens, {"direction": "input", ATTR_LLM_MODEL: model})
    metrics.tagging_tokens.add(output_tokens, {"direction": "output", ATTR_LLM_MODEL: model})


def _sanitized(span: Span, job_id: int, exc: BaseException) -> RuntimeError:
    """The error to raise for an exception nobody mapped to a job failure (a database error while storing, say).

    Its message could carry bound statement parameters, that is rationale, proposal and validation log, which come
    from the transcript. The span keeps the exception type only, one WARNING names the job and the type, and the
    returned error has neither a message of the original nor a cause. The caller raises it outside the `except`
    block, so it has no context either. The lease reaper requeues the job."""
    name = type(exc).__name__
    span.set_status(StatusCode.ERROR, name)
    log.warning("tag job %s failed unexpectedly: %s", job_id, name)
    return RuntimeError(f"tag job {job_id} failed: {name}")


def process_one_tag(
    factory: SessionFactory, classifier: Classifier, settings: Settings, *, transcripts_dir: Path
) -> bool:
    """Claim and run one tag job. True if a job was handled."""
    job = _claim(factory, settings)
    if job is None:
        return False
    job_id, attempts, recording_id, transcript_id, claim_token = job
    model = settings.LLM_MODEL
    # no automatic exception recording: an unexpected error is sanitized below before it leaves the span
    with get_tracer(__name__).start_as_current_span(
        "tag.job", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute(ATTR_JOB_ID, job_id)
        span.set_attribute(ATTR_RECORDING_ID, str(recording_id))
        if transcript_id is not None:
            span.set_attribute(ATTR_TRANSCRIPT_ID, str(transcript_id))
        span.set_attribute(ATTR_LLM_MODEL, model)
        failure: tuple[ErrorCode, str, bool, BaseException] | None = None
        unexpected: RuntimeError | None = None
        try:
            with Heartbeat(
                factory, job_id, attempts, settings.JOB_LEASE_S, settings.JOB_HEARTBEAT_S, claim_token=claim_token
            ):
                work = _load(factory, job, transcripts_dir)
                if work is None:
                    return True
                span.set_attribute(ATTR_TRANSCRIPT_ID, str(work.transcript_id))
                if _missing_key(settings):
                    raise LlmAuthError("LLM credentials missing: ANTHROPIC_API_KEY is not set")
                result, latency_ms = _classify(classifier, settings, work, work.text)
                version_id = _store(factory, job, work, result)
        except StaleClaim:
            log.warning("job %s was reaped and reclaimed; dropping its result", job_id)
        except InvalidOutput as exc:
            _count_tokens(model, exc.input_tokens, exc.output_tokens)  # the repairs were paid for
            failure = (ErrorCode.invalid_output, json.dumps(exc.validation_log), False, exc)
        except LlmUnavailable as exc:
            _count_tokens(
                model, exc.input_tokens, exc.output_tokens
            )  # calls that completed before the transport failed
            failure = (ErrorCode.llm_unavailable, str(exc), True, exc)
        except LlmAuthError as exc:
            _count_tokens(model, exc.input_tokens, exc.output_tokens)
            failure = (ErrorCode.auth_error, str(exc), False, exc)
        except _JobFailure as exc:
            failure = (exc.code, str(exc), exc.retry, exc)
        except Exception as exc:
            unexpected = _sanitized(span, job_id, exc)
        else:
            if version_id is not None:
                span.set_attribute(ATTR_CLASSIFIER_VERSION, str(version_id))
            metrics.tagging_latency_ms.record(latency_ms, {ATTR_LLM_MODEL: model})
            _count_tokens(model, result.input_tokens, result.output_tokens)
        if unexpected is not None:
            raise unexpected
        if failure is not None:
            code, message, retry, exc = failure
            # type and HTTP status only, in the log and on the span: the message and the chained provider cause
            # (`from exc`) can echo the request, so there is no `record_exception` and no `str(exc)` here
            what = _describe(exc)
            log.warning("tag job %s failed: %s: %s", job_id, code.value, what)
            span.set_attribute(ATTR_ERROR_CODE, code.value)
            span.set_status(StatusCode.ERROR, f"{code.value}: {what}")
            try:
                _record_failure(factory, job, code, message, retry=retry)
            except StaleClaim:
                log.warning("job %s was reaped and reclaimed; dropping its failure", job_id)
            except Exception as err:  # the message holds the validation log, which can quote the transcript
                unexpected = _sanitized(span, job_id, err)
            if unexpected is not None:
                raise unexpected
    return True


class PendingGauge:
    """Callback of the `vi.review.pending` gauge: pending suggestions per bucket, all three buckets, zeros included.

    It runs on the metrics reader's thread and must not raise: a database error is logged and the last counts are
    reported again.
    """

    def __init__(self, factory: Callable[[], Session]) -> None:
        self._factory = factory
        self._last: dict[str, int | float] = {bucket.value: 0 for bucket in Bucket}

    def __call__(self) -> dict[str, int | float]:
        try:
            with self._factory() as session:
                rows = session.execute(
                    select(TagSuggestion.bucket, func.count())
                    .where(TagSuggestion.status == SuggestionStatus.pending.value)
                    .group_by(TagSuggestion.bucket)
                )
                counts = {bucket: count for bucket, count in rows}
            self._last = {bucket.value: counts.get(bucket.value, 0) for bucket in Bucket}
        except Exception:
            log.warning(
                "vi.review.pending: counting pending suggestions failed; reporting the last counts", exc_info=True
            )
        return dict(self._last)
