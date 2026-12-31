# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parakeet-TDT through sherpa-onnx: decode, Silero VAD chunking, per-chunk recognition (design D4)."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from voiceintake.stt.audio import TARGET_RATE, decode_audio
from voiceintake.stt.engine import ModelInfo, Segment, TranscriptionResult, Word
from voiceintake.stt.model_files import ModelPaths
from voiceintake.telemetry import ATTR_STT_AUDIO_SECONDS, ATTR_STT_MODEL, get_tracer

WORD_START = "▁"  # SentencePiece word-start marker
VAD_WINDOW = 512


@dataclass(frozen=True)
class RawResult:
    """What the recognizer returns for one chunk; timestamps are seconds from the chunk start."""

    text: str
    tokens: tuple[str, ...]
    timestamps: tuple[float, ...]
    lang: str | None = None


@dataclass(frozen=True)
class AudioChunk:
    start_sample: int
    samples: np.ndarray


class Vad(Protocol):
    def split(self, samples: np.ndarray) -> list[AudioChunk]: ...


class Recognizer(Protocol):
    def recognize(self, samples: np.ndarray) -> RawResult: ...


def limit_chunks(chunks: Sequence[AudioChunk], chunk_max_s: float, sample_rate: int = TARGET_RATE) -> list[AudioChunk]:
    """Split any chunk longer than `chunk_max_s` into consecutive pieces of at most that length.

    Start offsets stay relative to the whole recording. Silero's own limit is a soft bound; this one is hard.
    """
    max_samples = max(1, int(chunk_max_s * sample_rate))
    limited: list[AudioChunk] = []
    for chunk in chunks:
        for i in range(0, max(len(chunk.samples), 1), max_samples):
            limited.append(AudioChunk(chunk.start_sample + i, chunk.samples[i : i + max_samples]))
    return limited


def group_tokens(
    tokens: Sequence[str], timestamps: Sequence[float], chunk_end: float, offset: float = 0.0
) -> tuple[Word, ...]:
    """Group tokens into words. A token beginning with a space or `▁` starts a word (the marker is dropped); any other
    token, punctuation included, extends the current word. A word ends where the next word starts (or at `chunk_end`).

    `timestamps` and `chunk_end` are relative to the chunk; `offset` shifts the result to whole-recording time.
    """
    starts: list[tuple[float, str]] = []
    for token, ts in zip(tokens, timestamps, strict=False):
        if token[:1] in (WORD_START, " ") or not starts:
            starts.append((max(ts, starts[-1][0]) if starts else ts, token.lstrip(WORD_START + " ")))
            continue
        starts[-1] = (starts[-1][0], starts[-1][1] + token)
    words = []
    for i, (start, text) in enumerate(starts):
        if not text:
            continue
        end = starts[i + 1][0] if i + 1 < len(starts) else chunk_end
        words.append(Word(start + offset, max(end, start) + offset, text))
    return tuple(words)


def build_segment(raw: RawResult, start_s: float, duration_s: float) -> Segment | None:
    """One chunk's result as a Segment in whole-recording time; None if the chunk has no speech text."""
    text = raw.text.strip()
    if not text:
        return None
    words = group_tokens(raw.tokens, raw.timestamps, duration_s, offset=start_s)
    return Segment(start_s, start_s + duration_s, text, words)


def stitch(chunks: Sequence[tuple[AudioChunk, RawResult]], sample_rate: int = TARGET_RATE) -> list[Segment]:
    """Offset each chunk's result by its start so segment and word times are relative to the whole recording."""
    segments = []
    for chunk, raw in chunks:
        segment = build_segment(raw, chunk.start_sample / sample_rate, len(chunk.samples) / sample_rate)
        if segment is not None:
            segments.append(segment)
    return segments


def pick_language(results: Sequence[RawResult]) -> str | None:
    """The most common non-empty language reported by the chunks, or None."""
    counts: dict[str, int] = {}
    for result in results:
        if result.lang:
            counts[result.lang] = counts.get(result.lang, 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


class SherpaVad:  # pragma: no cover -- thin seam over the sherpa-onnx native library; exercised by the slow test
    def __init__(self, model: Path, chunk_max_s: float) -> None:
        import sherpa_onnx

        config = sherpa_onnx.VadModelConfig()
        config.silero_vad.model = str(model)
        config.silero_vad.max_speech_duration = float(chunk_max_s)
        config.silero_vad.window_size = VAD_WINDOW
        config.sample_rate = TARGET_RATE
        self._config = config
        self._buffer_s = max(60.0, float(chunk_max_s) * 2)

    def split(self, samples: np.ndarray) -> list[AudioChunk]:
        import sherpa_onnx

        vad: Any = sherpa_onnx.VoiceActivityDetector(self._config, buffer_size_in_seconds=self._buffer_s)
        chunks: list[AudioChunk] = []

        def drain() -> None:
            while not vad.empty():
                seg = vad.front
                chunks.append(AudioChunk(int(seg.start), np.asarray(seg.samples, dtype=np.float32)))
                vad.pop()

        for i in range(0, len(samples), VAD_WINDOW):
            vad.accept_waveform(samples[i : i + VAD_WINDOW])
            drain()
        vad.flush()
        drain()
        return chunks


class SherpaRecognizer:  # pragma: no cover -- thin seam over the sherpa-onnx native library; exercised by the slow test
    def __init__(self, paths: ModelPaths, threads: int) -> None:
        import sherpa_onnx

        self._recognizer: Any = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(paths.encoder),
            decoder=str(paths.decoder),
            joiner=str(paths.joiner),
            tokens=str(paths.tokens),
            num_threads=threads,
            sample_rate=TARGET_RATE,
            model_type="nemo_transducer",
            provider="cpu",
        )

    def recognize(self, samples: np.ndarray) -> RawResult:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(TARGET_RATE, samples)
        self._recognizer.decode_stream(stream)
        result = stream.result
        return RawResult(
            text=str(result.text),
            tokens=tuple(result.tokens),
            timestamps=tuple(float(t) for t in result.timestamps),
            lang=str(result.lang) or None,
        )


class ParakeetEngine:
    def __init__(
        self,
        paths: ModelPaths,
        *,
        threads: int,
        chunk_max_s: float,
        info: ModelInfo,
        vad: Vad | None = None,
        recognizer: Recognizer | None = None,
    ) -> None:
        self.info = info
        self._model_name = info.model_name
        self._chunk_max_s = chunk_max_s
        self._vad: Vad = vad or SherpaVad(paths.vad, chunk_max_s)  # pragma: no cover -- default seam, injected in tests
        self._recognizer: Recognizer = recognizer or SherpaRecognizer(paths, threads)  # pragma: no cover -- same

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        tracer = get_tracer(__name__)
        attrs = {ATTR_STT_MODEL: self._model_name}
        with tracer.start_as_current_span("stt.decode", attributes=attrs) as span:
            samples = decode_audio(audio_path, TARGET_RATE)
            duration = len(samples) / TARGET_RATE
            span.set_attribute(ATTR_STT_AUDIO_SECONDS, duration)
        with tracer.start_as_current_span("stt.vad", attributes=attrs | {ATTR_STT_AUDIO_SECONDS: duration}):
            chunks = limit_chunks(self._vad.split(samples), self._chunk_max_s)
        raws: list[tuple[AudioChunk, RawResult]] = []
        with tracer.start_as_current_span("stt.recognize", attributes=attrs | {ATTR_STT_AUDIO_SECONDS: duration}):
            for chunk in chunks:
                raws.append((chunk, self._recognizer.recognize(chunk.samples)))
        segments = stitch(raws)
        language = pick_language([raw for _, raw in raws if raw.text.strip()])
        return TranscriptionResult(tuple(segments), duration, language)
