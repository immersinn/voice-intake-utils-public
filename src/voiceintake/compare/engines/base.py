# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `CutEngine` protocol, its value types and the fake used by tests and smoke runs (design D5)."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from voiceintake.stt.engine import Word


@dataclass(frozen=True)
class Cut:
    """One baseline segment to transcribe: seconds from the start of the whole recording."""

    index: int
    start: float
    end: float


@dataclass(frozen=True)
class CutResult:
    """One cut's output. `words` is None when the model gives no word timestamps; times are whole-recording seconds.

    `truncated` is True when an LLM decoder reached the new-token cap for this cut (design D5, row 32).
    """

    text: str
    words: tuple[Word, ...] | None = None
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    truncated: bool = False


class CutEngine(Protocol):
    """A loaded candidate model. `transcribe_cuts` gets the whole recording (16 kHz mono float32) and the cut list and
    returns one result per cut, in order, each decoded independently (no text carried between cuts)."""

    key: str

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]: ...

    def close(self) -> None:
        """Release the model (one model is loaded at a time, design D5)."""
        ...


class FakeCutEngine:
    """A deterministic engine for tests and smoke runs: `respond(cut_index, cut_seconds)` gives each cut's result.

    The default response is a fixed placeholder word per cut, never real speech. `fail_on` makes the n-th call of
    `transcribe_cuts` (1-based) raise, to simulate a crash in the middle of a model's recordings.
    """

    def __init__(
        self,
        key: str = "fake",
        respond: Callable[[Cut], CutResult] | None = None,
        fail_on: int | None = None,
        error: type[Exception] = RuntimeError,
    ) -> None:
        self.key = key
        self._respond = respond or (lambda cut: CutResult(text=f"w{cut.index}"))
        self._fail_on = fail_on
        self._error = error
        self.calls = 0
        self.closed = False

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        self.calls += 1
        if self._fail_on is not None and self.calls == self._fail_on:
            raise self._error(f"fake failure on call {self.calls}")
        return [self._respond(cut) for cut in cuts]

    def close(self) -> None:
        self.closed = True
