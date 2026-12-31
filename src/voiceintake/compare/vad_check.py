# SPDX-License-Identifier: AGPL-3.0-or-later
"""The VAD re-run of `vi compare run` (design D3, row 26): how the production VAD splits a recording compared with the
baseline's segments. The counts are information only; the cut list stays the baseline segments.

The match rule is a constant in code: a chunk matches a segment when both its start and its end are within one VAD
window (512 samples) of the segment's. Nothing here reads or stores transcript text.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from voiceintake.compare.engines.base import Cut
from voiceintake.stt.audio import TARGET_RATE
from voiceintake.stt.parakeet import VAD_WINDOW, AudioChunk, Vad, limit_chunks


@dataclass(frozen=True)
class VadCounts:
    """Per recording: post-limit VAD chunks with no baseline segment, and baseline segments with no VAD chunk."""

    dropped_chunks: int
    unmatched_segments: int


def count_unmatched(
    chunks: Sequence[AudioChunk], cuts: Sequence[Cut], sample_rate: int = TARGET_RATE, window: int = VAD_WINDOW
) -> VadCounts:
    """Match `chunks` (after the hard limit) against the baseline segments given as `cuts`."""
    spans = [(c.start_sample, c.start_sample + len(c.samples)) for c in chunks]
    segs = [(round(cut.start * sample_rate), round(cut.end * sample_rate)) for cut in cuts]

    def near(a: tuple[int, int], b: tuple[int, int]) -> bool:
        return abs(a[0] - b[0]) <= window and abs(a[1] - b[1]) <= window

    dropped = sum(1 for span in spans if not any(near(span, seg) for seg in segs))
    unmatched = sum(1 for seg in segs if not any(near(span, seg) for span in spans))
    return VadCounts(dropped, unmatched)


def rerun_vad(vad: Vad, samples: np.ndarray, cuts: Sequence[Cut], chunk_max_s: float) -> VadCounts:
    """Production's chunking (`split`, then `limit_chunks`) of `samples`, counted against `cuts`."""
    return count_unmatched(limit_chunks(vad.split(samples), chunk_max_s), cuts)
