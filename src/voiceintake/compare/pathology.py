# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure helpers for the per-segment pathology flags: n-gram loops, repeated characters, empty and odd-length output.

The loop and character flags see the raw text, because normalization drops fillers and punctuation (design D7, row 42).
"""

import statistics
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from itertools import groupby

LOOP_NGRAM = 3
LOOP_MIN_REPEATS = 3

# Set from the first real run (design rows 42, 47): ordinary text ran to 4 characters at most, Whisper's loops to 220+.
REPEATED_CHAR_MIN = 12

# A word count under this share of the median, or over the other, is a length outlier.
LENGTH_LOW = 0.5
LENGTH_HIGH = 1.5


def _is_edge_symbol(ch: str) -> bool:
    return unicodedata.category(ch).startswith(("P", "S"))


def raw_tokens(text: str) -> list[str]:
    """Whitespace-split, lower-cased words with punctuation and symbols trimmed from both ends.

    A token made only of punctuation or symbols is kept as it is, so ". . . ." gives four "." tokens. Fillers are kept
    and no empty token is produced.
    """
    tokens: list[str] = []
    for word in text.lower().split():
        start, end = 0, len(word)
        while start < end and _is_edge_symbol(word[start]):
            start += 1
        while end > start and _is_edge_symbol(word[end - 1]):
            end -= 1
        trimmed = word[start:end]
        tokens.append(trimmed or word)
    return tokens


def has_ngram_loop(tokens: Sequence[str]) -> bool:
    """True when some 3-gram occurs at least 3 times (overlapping occurrences count)."""
    counts = Counter(tuple(tokens[i : i + LOOP_NGRAM]) for i in range(len(tokens) - LOOP_NGRAM + 1))
    return any(n >= LOOP_MIN_REPEATS for n in counts.values())


def longest_char_run(text: str) -> int:
    """Longest run of one repeated non-whitespace character (case-sensitive); 0 when there is none."""
    runs = (len(list(group)) for char, group in groupby(text) if not char.isspace())
    return max(runs, default=0)


def has_char_run(text: str, threshold: int = REPEATED_CHAR_MIN) -> bool:
    return longest_char_run(text) >= threshold


def empty_models(word_counts: Mapping[str, int]) -> set[str]:
    """Models with no words where more than half of the other models have words."""
    flagged: set[str] = set()
    for model, count in word_counts.items():
        if count != 0:
            continue
        others = [c for m, c in word_counts.items() if m != model]
        if others and sum(1 for c in others if c > 0) * 2 > len(others):
            flagged.add(model)
    return flagged


def length_outliers(word_counts: Mapping[str, int]) -> set[str]:
    """Models whose word count is under 50 % or over 150 % of the median; none when the median is 0."""
    if not word_counts:
        return set()
    median = statistics.median(word_counts.values())
    if median == 0:
        return set()
    return {m for m, c in word_counts.items() if c < LENGTH_LOW * median or c > LENGTH_HIGH * median}
