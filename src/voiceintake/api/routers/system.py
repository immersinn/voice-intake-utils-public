# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health, config and stats."""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from voiceintake.api.deps import SessionDep, SettingsDep
from voiceintake.api.errors import ErrorBody
from voiceintake.api.schemas import HealthResponse, WorkerHealth
from voiceintake.db.enums import WorkerSeen
from voiceintake.db.models import WorkerStatus
from voiceintake.stats import Stats, compute_stats
from voiceintake.worker.status import WORKER_ROW_ID, WORKER_STALE_AFTER_S, utcnow

router = APIRouter(tags=["system"])
log = logging.getLogger(__name__)


def _now() -> datetime:
    return utcnow()


def _worker_health(session: Session) -> WorkerHealth:
    row = session.get(WorkerStatus, WORKER_ROW_ID)
    if row is None:
        return WorkerHealth(
            state=WorkerSeen.never_seen.value,
            last_seen_at=None,
            stt_model_name=None,
            stt_model_version=None,
            stt_state=None,
        )
    fresh = (_now() - row.last_seen_at).total_seconds() <= WORKER_STALE_AFTER_S
    return WorkerHealth(
        state=(WorkerSeen.ok if fresh else WorkerSeen.stale).value,
        last_seen_at=row.last_seen_at,
        stt_model_name=row.stt_model_name,
        stt_model_version=row.stt_model_version,
        stt_state=row.stt_state,
    )


@router.get("/health", responses={503: {"model": HealthResponse}})
def get_health(response: Response, session: SessionDep, settings: SettingsDep) -> HealthResponse:
    worker: WorkerHealth | None = None
    try:
        session.execute(text("SELECT 1"))  # untraced: UNTRACED_PATHS covers this request (telemetry.UntracedRequests)
        db = "ok"
        worker = _worker_health(session)  # a worker problem never fails the request: only the database does (D9)
    except Exception as exc:  # any driver or connection failure means "not ok"
        db = "error"
        worker = None
        response.status_code = 503
        # The request is not traced, so this line is the only record of why it failed (round 10 Q2). Only the type: a
        # driver error's message can carry the connection string.
        log.warning("health check failed: the database probe raised %s", type(exc).__name__)
    key = settings.ANTHROPIC_API_KEY
    key_configured = settings.LLM_PROVIDER == "fake" or (key is not None and bool(key.get_secret_value().strip()))
    return HealthResponse(db=db, llm_key_configured=key_configured, worker=worker)


@router.get("/config")
def get_config(settings: SettingsDep) -> dict[str, Any]:
    return settings.public_dict()


@router.get("/stats", responses={500: {"model": ErrorBody}})
def get_stats(session: SessionDep) -> Stats:
    return compute_stats(session)
