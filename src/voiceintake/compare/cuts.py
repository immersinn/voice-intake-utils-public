# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared cut list: the baseline transcript's segments, and slicing the decoded audio by them (design D3)."""

from collections.abc import Mapping, Sequence

import numpy as np

from voiceintake.compare.engines.base import Cut
from voiceintake.compare.errors import CUT_TOO_LONG, CompareError
from voiceintake.stt.audio import TARGET_RATE


def build_cuts(segments: Sequence[Mapping[str, object]]) -> list[Cut]:
    """One `Cut` per baseline segment, in order. `segments` is the `segments` list of a transcript JSON."""
    cuts: list[Cut] = []
    for index, segment in enumerate(segments):
        start, end = segment["start"], segment["end"]
        if not isinstance(start, int | float) or not isinstance(end, int | float):
            raise ValueError(f"segment {index} has no numeric start and end")
        cuts.append(Cut(index, float(start), float(end)))
    return cuts


def cut_bounds(cut: Cut, total_samples: int, sample_rate: int = TARGET_RATE) -> tuple[int, int]:
    """The sample range of a cut, rounded to the nearest sample and clamped to the array."""
    first = min(max(round(cut.start * sample_rate), 0), total_samples)
    last = min(max(round(cut.end * sample_rate), first), total_samples)
    return first, last


def slice_cut(audio: np.ndarray, cut: Cut, sample_rate: int = TARGET_RATE) -> np.ndarray:
    first, last = cut_bounds(cut, len(audio), sample_rate)
    return audio[first:last]


def slice_cuts(audio: np.ndarray, cuts: Sequence[Cut], sample_rate: int = TARGET_RATE) -> list[np.ndarray]:
    return [slice_cut(audio, cut, sample_rate) for cut in cuts]


def check_cut_lengths(cuts: Sequence[Cut], max_cut_s: float, sample_rate: int = TARGET_RATE) -> None:
    """Raise `cut_too_long` when any cut is longer than the model's window (the message gives counts, never text).

    Lengths are compared in rounded samples, as `cut_bounds` slices them, so float noise in the bounds
    (2.304 to 32.304 is 30.000000000000004 s) cannot reject a cut of exactly the limit.
    """
    limit = round(max_cut_s * sample_rate)
    lengths = {cut.index: round(cut.end * sample_rate) - round(cut.start * sample_rate) for cut in cuts}
    too_long = [cut for cut in cuts if lengths[cut.index] > limit]
    if too_long:
        longest = max(lengths[cut.index] for cut in too_long) / sample_rate
        raise CompareError(
            CUT_TOO_LONG,
            f"{len(too_long)} of {len(cuts)} cuts exceed {max_cut_s:g} s "
            f"(longest {longest:.1f} s, first cut {too_long[0].index})",
        )
