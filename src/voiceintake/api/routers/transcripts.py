# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transcripts: detail with segments, and the raw Markdown file."""

import json
import logging
import uuid

from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import ValidationError

from voiceintake.api.deps import SessionDep, SettingsDep
from voiceintake.api.errors import ErrorBody, not_found
from voiceintake.api.schemas import TranscriptDetail, TranscriptSegment
from voiceintake.db.enums import TranscriptStatus
from voiceintake.db.models import Recording, Transcript
from voiceintake.transcript_files import inside, lock_for_reading

router = APIRouter(tags=["transcripts"])
log = logging.getLogger(__name__)


def _segments(root: str, transcript: Transcript) -> list[TranscriptSegment]:
    if transcript.status != TranscriptStatus.done.value:
        return []
    path = inside(root, transcript.json_path)
    if path is None:
        log.warning("transcript %s: JSON sidecar missing or outside the transcripts folder", transcript.id)
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [TranscriptSegment.model_validate(seg) for seg in data["segments"]]
    except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
        # Only the type: a ValidationError quotes the offending input, which is transcript text (ADR-0016).
        log.warning("transcript %s: JSON sidecar unreadable (%s)", transcript.id, type(exc).__name__)
        return []


@router.get("/transcripts/{transcript_id}", responses={404: {"model": ErrorBody}})
def get_transcript(transcript_id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> TranscriptDetail:
    transcript = session.get(Transcript, transcript_id)
    if transcript is None:
        raise not_found("transcript")
    transcript = lock_for_reading(session, transcript)  # waits for a re-transcription moving the files
    rec = session.get(Recording, transcript.recording_id)
    columns = {k: getattr(transcript, k) for k in TranscriptDetail.model_fields if hasattr(transcript, k)}
    return TranscriptDetail(
        **columns,
        duration_s=rec.duration_s if rec else None,
        segments=_segments(settings.TRANSCRIPTS_DIR, transcript),
    )


@router.get(
    "/transcripts/{transcript_id}/markdown",
    response_class=FileResponse,
    responses={404: {"model": ErrorBody}},
)
def get_transcript_markdown(transcript_id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> FileResponse:
    transcript = session.get(Transcript, transcript_id)
    if transcript is None:
        raise not_found("transcript")
    transcript = lock_for_reading(session, transcript)  # waits for a re-transcription moving the files
    path = inside(settings.TRANSCRIPTS_DIR, transcript.md_path)
    if path is None:
        raise not_found("transcript file")
    return FileResponse(path, media_type="text/markdown; charset=utf-8")
