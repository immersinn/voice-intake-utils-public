# SPDX-License-Identifier: AGPL-3.0-or-later
"""Word normalization for comparison (design D7, D8; spec "Text normalization for comparison").

Raw words come from a segment's `words` when present, else from whitespace-splitting its text. Each raw word is
normalized on its own with transformers' Whisper `EnglishTextNormalizer`, so a word that normalizes to nothing
(punctuation, a filler) is dropped from alignment while the raw word stays available for display. `normalize_text` is
the full-string form used by the formatting check. `transformers` (without torch) is imported only inside
`english_normalizer`, through `importlib`, so the production image can load the compare commands without it.
"""

import functools
import importlib
import importlib.resources
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

SPELLING_RESOURCE = "english_spelling.json"
NORMALIZER_MODULE = "transformers.models.whisper.english_normalizer"


@dataclass(frozen=True)
class RawWord:
    """One word as the model wrote it, with its timing when the engine gave one."""

    text: str
    start: float | None
    end: float | None


@dataclass(frozen=True)
class NormToken:
    """A normalized token and the index of the raw word (in the segment's raw-word list) it came from."""

    norm: str
    raw_index: int


def _time(value: Any) -> float | None:
    """A word timestamp as a float; ValueError (text-free) when it is present but not a finite number."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("a word timestamp is not a number")  # NaN or infinity would write invalid JSON (Copilot)
    return float(value)


def raw_words(segment: Mapping[str, Any]) -> list[RawWord]:
    """The raw words of a segment: its `words` with text when there are any, else its text split on whitespace.

    A `words` entry holding several words is split on whitespace. Its pieces get no timestamps: the entry's bounds are
    not theirs. Production Parakeet transcripts hold one entry per segment (design row 52).
    """
    words = segment.get("words")
    if isinstance(words, list):
        out: list[RawWord] = []
        for w in words:
            pieces = str(w.get("text") or "").split()  # a JSON null is no text, not the word "None"
            if len(pieces) == 1:
                out.append(RawWord(text=pieces[0], start=_time(w.get("start")), end=_time(w.get("end"))))
            else:
                out.extend(RawWord(text=p, start=None, end=None) for p in pieces)
        if out:
            return out
    return [RawWord(text=t, start=None, end=None) for t in str(segment.get("text") or "").split()]


@functools.cache
def english_normalizer() -> Callable[[str], str]:
    """The Whisper English normalizer with the committed spelling map, built once per process."""
    spelling = json.loads(
        importlib.resources.files("voiceintake.compare").joinpath(SPELLING_RESOURCE).read_text(encoding="utf-8")
    )
    module: Any = importlib.import_module(NORMALIZER_MODULE)
    normalizer: Callable[[str], str] = module.EnglishTextNormalizer(spelling)
    return normalizer


def normalize_text(text: str) -> str:
    """Normalize a whole string (the formatting check of D8)."""
    return english_normalizer()(text)


def normalize_words(words: Sequence[RawWord]) -> list[NormToken]:
    """Normalize each raw word on its own; a word may give no token or several, all with the word's index."""
    norm = english_normalizer()
    out: list[NormToken] = []
    for index, word in enumerate(words):
        for piece in norm(word.text).split():
            if any(ch.isalnum() for ch in piece):  # the normalizer keeps a bare "." for "..."; that is not a word
                out.append(NormToken(norm=piece, raw_index=index))
    return out
