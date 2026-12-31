# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech-to-text engine interface (design D4) and the values passed between the engine, the writers and the worker."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


class DecodeError(Exception):
    """The audio file cannot be read or decoded (error code `decode_error`)."""


class ModelDownloadError(Exception):
    """A pinned file could not be downloaded or verified (the comparison's VAD cache, `compare.fetch`)."""


class ModelMissingError(Exception):
    """The model folder baked into the worker image is missing, incomplete or for another commit (`model_missing`)."""


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Segment:
    """One VAD chunk; times are seconds from the start of the whole recording."""

    start: float
    end: float
    text: str
    words: tuple[Word, ...] = ()


@dataclass(frozen=True)
class TranscriptionResult:
    segments: tuple[Segment, ...]
    duration_s: float
    language: str | None


@dataclass(frozen=True)
class ModelInfo:
    """What a transcript records about the engine: `engine`, `model_name`, `model_version` (D7)."""

    engine: str
    model_name: str
    model_version: str


@dataclass(frozen=True)
class TranscriptMeta:
    """Front matter of `transcriptions/<recording_id>.md`; every field equals the database value."""

    recording_id: uuid.UUID
    original_name: str
    device_path: str | None
    recorded_at: datetime | None
    duration_s: float
    engine: str
    model: str
    model_version: str
    language: str | None
    created_at: datetime


class SttEngine(Protocol):
    info: ModelInfo

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        """Transcribe one file. Raises DecodeError if the audio cannot be decoded."""
        ...
