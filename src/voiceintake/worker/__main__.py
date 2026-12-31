# SPDX-License-Identifier: AGPL-3.0-or-later
"""Worker entry point: `python -m voiceintake.worker`."""

import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from voiceintake import metrics
from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import ErrorCode, SttState
from voiceintake.db.queue import reap_expired
from voiceintake.db.session import get_session_factory
from voiceintake.stt import create_engine
from voiceintake.stt.engine import ModelMissingError, SttEngine
from voiceintake.telemetry import (
    SERVICE_WORKER,
    get_tracer,
    init_telemetry,
    instrument_langchain,
    record_error,
    shutdown_telemetry,
)
from voiceintake.worker.status import StatusReporter, utcnow
from voiceintake.worker.tag import ClassifierFactory, PendingGauge, create_classifier, process_one_tag
from voiceintake.worker.transcribe import fail_without_engine, process_one

ALIVE_FILE = Path("/tmp/vi-worker-alive")  # noqa: S108 -- container-local liveness file read by the compose healthcheck
log = logging.getLogger("voiceintake.worker")
EngineFactory = Callable[[Settings], SttEngine]


class EngineHolder:
    """The speech engine, created in a background thread so the reaper and liveness file keep ticking meanwhile."""

    STARTING, READY, FAILED = "starting", "ready", "failed"

    def __init__(self) -> None:
        self.state = self.STARTING
        self.stt_state = SttState.starting  # what the status row says (design D9)
        self.engine: SttEngine | None = None
        self.error = ""
        self.error_code = ErrorCode.model_missing
        self.fatal = False  # a configuration error: retrying cannot help


def _create_engine_loop(
    holder: EngineHolder,
    stop: threading.Event,
    settings: Settings,
    engine_factory: EngineFactory,
    retry_s: float,
    reporter: StatusReporter,
) -> None:
    reporter.tick(holder.stt_state)  # `starting`, at once
    while not stop.is_set():
        with get_tracer(__name__).start_as_current_span("worker.engine_init") as span:
            try:
                holder.engine = engine_factory(settings)
                holder.state = EngineHolder.READY
                holder.stt_state = SttState.ready
                reporter.tick(holder.stt_state)
                return
            except ModelMissingError as exc:
                code = ErrorCode.model_missing
                record_error(span, code.value, exc)
                log.error(
                    "%s: the model folder baked into the image is missing or incomplete; retrying in %ss",
                    code.value,
                    retry_s,
                )
                holder.error = "the model folder is missing, incomplete or for another model revision"  # no path
                holder.error_code = code
                holder.state = EngineHolder.FAILED
                holder.stt_state = SttState.model_missing
            except Exception as exc:
                code = ErrorCode.transcribe_error
                record_error(span, code.value, exc)
                log.exception("engine configuration error: speech engine cannot be created; not retrying")
                holder.error = f"engine configuration error: {exc}"
                holder.error_code = code
                holder.fatal = True
                holder.state = EngineHolder.FAILED
                holder.stt_state = SttState.config_error
                reporter.tick(holder.stt_state)
                return
        reporter.tick(holder.stt_state)
        stop.wait(retry_s)


def _transcribe_loop(
    holder: EngineHolder,
    stop: threading.Event,
    settings: Settings,
    factory: sessionmaker[Session],
    transcripts_dir: Path,
    idle_s: float,
    engine_retry_s: float,
) -> None:
    while not stop.is_set():
        handled = False
        try:
            if holder.state == EngineHolder.READY and holder.engine is not None:
                handled = process_one(factory, holder.engine, settings, transcripts_dir=transcripts_dir)
            elif holder.state == EngineHolder.FAILED:
                handled = fail_without_engine(
                    factory,
                    settings,
                    holder.error if holder.fatal else f"model unavailable: {holder.error}",
                    code=holder.error_code,
                    delay_s=engine_retry_s,
                )
        except Exception:
            log.exception("transcribe loop error")
        if not handled:
            stop.wait(idle_s)


def _tag_loop(
    stop: threading.Event,
    settings: Settings,
    factory: sessionmaker[Session],
    transcripts_dir: Path,
    classifier_factory: ClassifierFactory,
    idle_s: float,
    retry_s: float,
) -> None:
    classifier = None
    while not stop.is_set():
        if classifier is None:
            try:
                classifier = classifier_factory(settings)
            except Exception:  # the transcribe threads are unaffected; tag jobs wait in the queue
                log.exception("classifier could not be created; retrying in %ss", retry_s)
                stop.wait(retry_s)
                continue
        handled = False
        try:
            handled = process_one_tag(factory, classifier, settings, transcripts_dir=transcripts_dir)
        except Exception as exc:
            # the type only: a traceback or message could carry bound statement parameters or request text
            log.error("tag loop error: %s", type(exc).__name__)
        if not handled:
            stop.wait(idle_s)


def run_forever(
    stop: threading.Event,
    *,
    settings: Settings,
    alive_file: Path,
    interval_s: float = 5,
    engine_factory: EngineFactory = create_engine,
    classifier_factory: ClassifierFactory | None = None,
    session_factory: sessionmaker[Session] | None = None,
    idle_s: float = 1.0,
    engine_retry_s: float = 60,
    join_timeout_s: float = 10,
    clock: Callable[[], datetime] = utcnow,
) -> None:
    """Reap expired leases and touch `alive_file` every `interval_s`; run the transcribe threads, and `TAG_CONCURRENCY`
    tag threads when there is a `classifier_factory`, until `stop` is set. `main` passes `create_classifier`; the
    default of no tag threads keeps a test of the loop from ever building a real chat model."""
    factory = session_factory or get_session_factory(settings.database_url)
    holder = EngineHolder()
    reporter = StatusReporter(factory, settings, clock=clock)
    threads = [
        threading.Thread(
            target=_create_engine_loop,
            args=(holder, stop, settings, engine_factory, engine_retry_s, reporter),
            name="engine-init",
            daemon=True,
        ),
        *(
            threading.Thread(
                target=_transcribe_loop,
                args=(holder, stop, settings, factory, Path(settings.TRANSCRIPTS_DIR), idle_s, engine_retry_s),
                name=f"transcribe-{n}",
                daemon=True,
            )
            for n in range(max(settings.TRANSCRIBE_CONCURRENCY, 1))
        ),
        *(
            threading.Thread(
                target=_tag_loop,
                args=(
                    stop,
                    settings,
                    factory,
                    Path(settings.TRANSCRIPTS_DIR),
                    classifier_factory,
                    idle_s,
                    engine_retry_s,
                ),
                name=f"tag-{n}",
                daemon=True,
            )
            for n in range(max(settings.TAG_CONCURRENCY, 1) if classifier_factory is not None else 0)
        ),
    ]
    for thread in threads:
        thread.start()
    try:
        while not stop.is_set():
            try:
                with factory() as session:
                    reaped = reap_expired(session)
                    session.commit()
                if reaped:
                    log.warning("reaped %d expired job lease(s)", reaped)
            except Exception:
                log.exception("reaper failed")
            reporter.tick(holder.stt_state)
            alive_file.touch()
            stop.wait(interval_s)
    finally:
        stop.set()
        deadline = time.monotonic() + join_timeout_s
        for thread in threads:
            thread.join(max(deadline - time.monotonic(), 0))
        alive = [t.name for t in threads if t.is_alive()]
        if alive:  # daemon threads; the reaper recovers a lease left by a long transcription
            log.warning("worker threads still running at shutdown: %s", ", ".join(alive))


def install_sigterm(stop: threading.Event) -> None:
    def handler(signum: int, frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def warn_about_fakes(settings: Settings) -> None:
    """One WARNING naming each fake in use; fixture content never goes to the log."""
    fakes = [
        f"{name}=fake"
        for name, value in (("STT_ENGINE", settings.STT_ENGINE), ("LLM_PROVIDER", settings.LLM_PROVIDER))
        if value == "fake"
    ]
    if fakes:
        log.warning(
            "FAKES IN USE (%s): transcripts and categories are canned; for throwaway stacks only", ", ".join(fakes)
        )


def main() -> int:
    settings = get_settings()
    warn_about_fakes(settings)
    # METRICS_GAUGE_S is the metrics export interval: the pending gauge reaches the export within that time
    init_telemetry(SERVICE_WORKER, settings, export_interval_s=settings.METRICS_GAUGE_S)
    instrument_langchain()
    metrics.register_review_pending_gauge(PendingGauge(get_session_factory(settings.database_url)))
    stop = threading.Event()
    install_sigterm(stop)
    try:
        run_forever(stop, settings=settings, alive_file=ALIVE_FILE, classifier_factory=create_classifier)
    finally:
        shutdown_telemetry()
    return 0


if __name__ == "__main__":  # pragma: no cover -- thin module entry point, main() is tested
    sys.exit(main())
