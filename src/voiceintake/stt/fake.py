# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fake speech engine and the fixture file shared with the fake chat model.

`FakeEngine` is the scripted in-process engine of the tests. `FixtureEngine` is what `STT_ENGINE=fake` builds in a
throwaway stack; `LLM_PROVIDER=fake` reads the same file (`voiceintake.tagging.fake_llm`). Both need
`VI_ALLOW_FAKES=true`; `Settings` refuses to load otherwise.

`FAKE_FIXTURES` is the path of a JSON file, keyed by the sha256 (lower-case hex) of the audio file's bytes:

    {"recordings": {"<audio sha256 hex>": {
        "duration_s": 42.0,                       required, seconds
        "language": null,                         optional, a language code or null (default null)
        "segments": [{"start": 0.0, "end": 6.1, "text": "..."}],     required, at least one; end >= start
        "classification": {                       optional; without it the fake model gives its default answer
            "best": "<category name>",            an existing category, matched ignoring case
            "confidence": 0.93,                   0.0 to 1.0
            "alternatives": [{"category": "<name>", "confidence": 0.4}],   optional, default []
            "proposal": {"name": "...", "kind": "journal|article|project", "description": "..."} or null,
            "rationale": "..."}}}}                optional, default "Canned answer from the fake fixtures."

Unknown extra keys are an error. The fake model finds the entry whose transcript (the segment texts, whitespace
collapsed, joined by single spaces) is what the prompt shows, so a fixture's text must be distinctive. `best` or an
alternative that names no active category is dropped (best falls back to the first category). An alternative is
capped at the best confidence and repeated names are dropped. A `proposal` is sent with the rationale as its reason.

Audio with no entry (or no `FAKE_FIXTURES`) gets the transcript "This is a fake transcript." with the decoded
duration of the file, or 1.0 s when it cannot be decoded. Words are made from each segment's text: split on spaces and
spaced evenly across the segment. The model info reads engine/model `fake`, so transcripts are visibly fake.
"""

import hashlib
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from voiceintake.stt.audio import decode_audio
from voiceintake.stt.engine import DecodeError, ModelInfo, Segment, TranscriptionResult, Word
from voiceintake.tagging.schema import CATEGORY_KINDS, NAME_MAX_CHARS


def default_segments() -> tuple[Segment, ...]:
    words = (Word(0.0, 0.5, "hello"), Word(0.5, 1.0, "world"))
    return (Segment(0.0, 1.0, "hello world", words),)


class FakeEngine:
    def __init__(
        self,
        segments: Sequence[Segment] | None = None,
        language: str | None = "en",
        duration_s: float = 1.0,
        raise_decode_error: bool = False,
        decode: bool = False,
    ) -> None:
        self.info = ModelInfo("fake", "fake/model", "0")
        self.segments = tuple(segments) if segments is not None else default_segments()
        self.language = language
        self.duration_s = duration_s
        self.raise_decode_error = raise_decode_error
        self.decode = decode
        self.calls: list[Path] = []

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        self.calls.append(audio_path)
        if self.raise_decode_error:
            raise DecodeError("fake decode error")
        duration = self.duration_s
        if self.decode:
            duration = len(decode_audio(audio_path)) / 16000
        return TranscriptionResult(self.segments, duration, self.language)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FixtureSegment(_Strict):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str

    @model_validator(mode="after")
    def _ordered(self) -> FixtureSegment:
        if self.end < self.start:
            raise ValueError("segment end is before its start")
        return self


class FixtureAlternative(_Strict):
    category: str
    confidence: float = Field(ge=0, le=1)


class FixtureProposal(_Strict):
    name: str = Field(max_length=NAME_MAX_CHARS)
    kind: str
    description: str

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, kind: str) -> str:
        if kind not in CATEGORY_KINDS:
            raise ValueError(f"proposal kind must be one of {', '.join(CATEGORY_KINDS)}")
        return kind


class FixtureClassification(_Strict):
    best: str
    confidence: float = Field(ge=0, le=1)
    alternatives: list[FixtureAlternative] = Field(default_factory=lambda: [])
    proposal: FixtureProposal | None = None
    rationale: str = "Canned answer from the fake fixtures."


class FixtureRecording(_Strict):
    duration_s: float = Field(ge=0)
    language: str | None = None
    segments: list[FixtureSegment] = Field(min_length=1)
    classification: FixtureClassification | None = None

    @property
    def text(self) -> str:
        """The transcript text as the prompt shows it: segment texts joined, whitespace collapsed."""
        return " ".join(" ".join(seg.text for seg in self.segments).split())


class FakeFixtures(_Strict):
    recordings: dict[str, FixtureRecording] = Field(default_factory=lambda: {})
    # The identity the fixture engine reports; a throwaway stack switches it to exercise re-transcription (design D2).
    model_name: str = Field(default="fake", min_length=1, max_length=200)
    model_version: str = Field(default="0", min_length=1, max_length=100)


def load_fixtures(path: str | None) -> FakeFixtures:
    """The parsed `FAKE_FIXTURES` file; empty when there is no path. A bad file is a `ValueError`."""
    if not path:
        return FakeFixtures()
    try:
        return FakeFixtures.model_validate_json(Path(path).read_bytes())
    except OSError as exc:
        raise ValueError(f"FAKE_FIXTURES {path!r} cannot be read: {exc.strerror or type(exc).__name__}") from exc
    except ValidationError as exc:
        # Error types and messages only: the input, its context and the chain could carry a fixture's transcript text.
        problems = "; ".join(sorted({f"{err['type']}: {err['msg']}" for err in exc.errors(include_input=False)}))
        raise ValueError(f"FAKE_FIXTURES {path!r} is not valid ({exc.error_count()} errors): {problems}") from None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


DEFAULT_TEXT = "This is a fake transcript."
FALLBACK_DURATION_S = 1.0


def _with_words(start: float, end: float, text: str) -> Segment:
    pieces = text.split()
    if not pieces:
        return Segment(start, end, text)
    step = (end - start) / len(pieces)
    words = tuple(Word(start + i * step, start + (i + 1) * step, piece) for i, piece in enumerate(pieces))
    return Segment(start, end, text, words)


class FixtureEngine:
    """`STT_ENGINE=fake`: answers from the fixture whose audio hash matches, else a short default transcript."""

    def __init__(self, fixtures: FakeFixtures) -> None:
        self.info = ModelInfo("fake", fixtures.model_name, fixtures.model_version)
        self._fixtures = fixtures

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        try:
            digest = file_sha256(audio_path)
        except OSError as exc:
            raise DecodeError(f"cannot read {audio_path.name}: {exc.strerror or type(exc).__name__}") from exc
        recording = self._fixtures.recordings.get(digest)
        if recording is not None:
            segments = tuple(_with_words(seg.start, seg.end, seg.text) for seg in recording.segments)
            return TranscriptionResult(segments, recording.duration_s, recording.language)
        try:
            duration = len(decode_audio(audio_path)) / 16000
        except DecodeError:
            duration = FALLBACK_DURATION_S
        return TranscriptionResult((_with_words(0.0, duration, DEFAULT_TEXT),), duration, None)
