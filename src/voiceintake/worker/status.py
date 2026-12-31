# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker's status row (design D9): written by the worker, read by `GET /api/health`.

No threads and no engine here, so the api can import the constants without importing the worker's loops. The row holds
the start time, the last-seen time, the model identity and the speech-to-text state: no transcript text, no paths.
"""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.enums import SttState
from voiceintake.db.models import WorkerStatus
from voiceintake.stt.model_files import configured_identity

WORKER_STATUS_INTERVAL_S = 300  # a refresh at least this often (design row 28)
WORKER_STALE_AFTER_S = 660  # two missed writes plus 60 s slack
WORKER_ROW_ID = "worker"

log = logging.getLogger("voiceintake.worker.status")


def utcnow() -> datetime:
    return datetime.now(UTC)


class StatusReporter:
    """Upserts the one status row: when the state changes, and when the interval has passed since the last good write.

    `tick` is called on the worker's 5 s loop and by the engine thread at once on a state change. A failed write is
    logged (the exception type only: a driver message can carry the connection string) and retried on the next call.
    """

    def __init__(
        self,
        factory: sessionmaker[Session],
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utcnow,
        interval_s: float = WORKER_STATUS_INTERVAL_S,
    ) -> None:
        self._factory = factory
        self._settings = settings
        self._clock = clock
        self._interval_s = interval_s
        self._lock = threading.Lock()
        self._started_at = clock()
        self._last_write: datetime | None = None
        self._written_state: SttState | None = None
        self._identity: tuple[str | None, str | None] | None = None

    def _model_identity(self) -> tuple[str | None, str | None]:
        if self._identity is None:
            try:
                info = configured_identity(self._settings)
                self._identity = (info.model_name, info.model_version)
            except Exception as exc:  # the identity is informative; a worker without it still reports its state
                log.error("worker status: the model identity could not be read: %s", type(exc).__name__)
                return (None, None)
        return self._identity

    def tick(self, state: SttState) -> bool:
        """Write the row if due; return whether a write happened."""
        with self._lock:
            now = self._clock()
            due = (
                self._last_write is None
                or state != self._written_state
                or (now - self._last_write).total_seconds() >= self._interval_s
            )
            if not due:
                return False
            name, version = self._model_identity()
            values = {
                "started_at": self._started_at,
                "last_seen_at": now,
                "stt_model_name": name,
                "stt_model_version": version,
                "stt_state": state.value,
            }
            try:
                with self._factory() as session:
                    stmt = insert(WorkerStatus).values(id=WORKER_ROW_ID, **values)
                    session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=values))
                    session.commit()
            except Exception as exc:
                log.error("worker status write failed (retrying on the next tick): %s", type(exc).__name__)
                return False
            self._last_write = now
            self._written_state = state
            return True
