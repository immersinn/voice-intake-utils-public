# SPDX-License-Identifier: AGPL-3.0-or-later
"""Readers of transcript files wait for a re-transcription in progress (adopt-fluid-speech-pro design D3, row 32)."""

import json
import threading
from pathlib import Path
from typing import Any

from db_helpers import make_pending_suggestion, seed_category, wait_for_lock_wait
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.models import Recording, Transcript


def _sidecar(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps({"segments": [{"start": 0.0, "end": 1.0, "text": text}]}), encoding="utf-8")
    return path


def test_a_review_item_request_during_the_switch_waits_and_reads_the_committed_path(
    client: TestClient, session: Session, settings: Settings
) -> None:
    root = Path(settings.TRANSCRIPTS_DIR)
    live = _sidecar(root, "r.json", "version two text")
    kept = _sidecar(root / "_superseded", "r.v2.json", "version two text")
    s = make_pending_suggestion(session, seed_category(session))
    transcript = session.get_one(Transcript, s.transcript_id)
    transcript.json_path = str(live)
    session.commit()
    live.unlink()  # the switch is renaming files: the path the reader would find in its first query is gone

    engine = session.get_bind()
    assert isinstance(engine, Engine)
    switch = sessionmaker(engine)()
    switch.get_one(Recording, transcript.recording_id, with_for_update=True)  # the switch holds the recording row
    responses: list[Any] = []  # TestClient's response type differs from httpx.Response for pyright
    reader = threading.Thread(target=lambda: responses.append(client.get(f"/api/review/items/{s.id}")))
    reader.start()
    try:
        wait_for_lock_wait(engine)  # the reader is queued behind the switch
        assert reader.is_alive() and responses == []
        switch.execute(update(Transcript).where(Transcript.id == transcript.id).values(json_path=str(kept)))
        switch.commit()
    finally:
        switch.close()
        reader.join(10)
    assert not reader.is_alive()
    (response,) = responses
    assert response.status_code == 200
    assert response.json()["excerpt"] == "version tw"  # the classifier version keeps 10 characters
