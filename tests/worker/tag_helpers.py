# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builders for the tag tests: a queued tag job with its transcript file, a classifier over a scripted chat model."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import anthropic
import httpx2
from db_helpers import make_job, make_recording, make_transcript
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from tagging.fake_llm import ScriptedChatModel, Step

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Category, Job, Recording, Transcript
from voiceintake.tagging.graph import Classifier, build_classifier

TEXT = "I had a long day at work and wrote down my secret plan for the weekend."


@dataclass(frozen=True)
class TagCase:
    recording: Recording
    transcript: Transcript
    job: Job


def write_transcript_json(directory: Path, name: str, text: str) -> Path:
    """A transcript sidecar as `write_transcript` writes it (only the parts the tag job reads)."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    segments = [{"start": 0.0, "end": 1.0, "text": text}]
    path.write_text(json.dumps({"recording_id": name, "segments": segments}), encoding="utf-8")
    return path


def queue_tag(session: Session, settings: Settings, *, text: str = TEXT, **recording: Any) -> TagCase:
    """A recording with a `done` transcript (file included) and a queued `tag` job for it; commits."""
    rec = make_recording(session, **recording)
    path = write_transcript_json(Path(settings.TRANSCRIPTS_DIR), str(rec.id), text)
    transcript = make_transcript(session, rec, TranscriptStatus.done, json_path=str(path))
    job = make_job(session, rec, JobKind.tag, JobStatus.queued, transcript_id=transcript.id, max_attempts=3)
    session.commit()
    return TagCase(rec, transcript, job)


def make_classifier(script: Sequence[Step], **over: Any) -> tuple[Classifier, ScriptedChatModel]:
    """The worker's classifier settings over a scripted model; backoff is almost instant."""
    llm = ScriptedChatModel(script)
    options: dict[str, Any] = {
        "max_repairs": 2,
        "transport_retries": 3,
        "t_high": 0.8,
        "retry_initial_interval": 0.001,
        "retry_jitter": False,
    }
    return build_classifier(llm, **{**options, **over}), llm


def category_key(session: Session, name: str) -> str:
    """The key (`C1`...) the classifier gives an active category: creation order, the order of the UUIDv7 ids."""
    categories = sorted(session.scalars(select(Category).where(Category.active.is_(True))), key=lambda c: str(c.id))
    return f"C{[c.name for c in categories].index(name) + 1}"


def anthropic_answer(answer: dict[str, Any], *, input_tokens: int = 50, output_tokens: int = 10) -> httpx2.Response:
    """A Messages API answer carrying `answer` as the model's JSON text."""
    return httpx2.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": json.dumps(answer)}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        },
    )


def anthropic_error(status: int, kind: str) -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": "test"}})


def serve_offline(chat: BaseChatModel, handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
    """Point a `ChatAnthropic` at a mock transport: every request goes to `handler`, none reaches a network."""
    cast(ChatAnthropic, chat)._client = anthropic.Anthropic(  # noqa: SLF001 -- keep every request off the network
        api_key="test-key",
        base_url="http://anthropic.invalid",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
