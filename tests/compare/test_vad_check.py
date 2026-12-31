# SPDX-License-Identifier: AGPL-3.0-or-later
"""The VAD re-run counts (task 3.6, design D3 and row 26): the match rule and the hard chunk limit."""

import numpy as np
import pytest

from voiceintake.compare.engines.base import Cut
from voiceintake.compare.vad_check import VadCounts, count_unmatched, rerun_vad
from voiceintake.stt.parakeet import VAD_WINDOW, AudioChunk

SR = 16000


def chunk(start_s: float, length_s: float) -> AudioChunk:
    return AudioChunk(round(start_s * SR), np.zeros(round(length_s * SR), dtype=np.float32))


def test_each_segment_matching_one_chunk_counts_nothing() -> None:
    chunks = [chunk(0, 1), chunk(2, 1)]
    cuts = [Cut(0, 0.0, 1.0), Cut(1, 2.0, 3.0)]
    assert count_unmatched(chunks, cuts) == VadCounts(0, 0)


def test_one_extra_chunk_is_a_dropped_chunk() -> None:
    chunks = [chunk(0, 1), chunk(2, 1), chunk(4, 0.5)]
    cuts = [Cut(0, 0.0, 1.0), Cut(1, 2.0, 3.0)]
    assert count_unmatched(chunks, cuts) == VadCounts(1, 0)


def test_a_segment_with_no_chunk_is_unmatched() -> None:
    assert count_unmatched([chunk(0, 1)], [Cut(0, 0.0, 1.0), Cut(1, 2.0, 3.0)]) == VadCounts(0, 1)


@pytest.mark.parametrize(
    ("offset", "matches"), [(0, True), (VAD_WINDOW, True), (-VAD_WINDOW, True), (VAD_WINDOW + 1, False)]
)
def test_the_window_is_inclusive_at_512_samples_on_start_and_on_end(offset: int, matches: bool) -> None:
    base = AudioChunk(SR, np.zeros(SR, dtype=np.float32))
    start_shift = AudioChunk(SR + offset, np.zeros(SR - offset, dtype=np.float32))  # same end, shifted start
    end_shift = AudioChunk(SR, np.zeros(SR + offset, dtype=np.float32))  # same start, shifted end
    cut = [Cut(0, 1.0, 2.0)]
    expected = VadCounts(0, 0) if matches else VadCounts(1, 1)
    assert count_unmatched([start_shift], cut) == expected
    assert count_unmatched([end_shift], cut) == expected
    assert count_unmatched([base], cut) == VadCounts(0, 0)


class Scripted:
    def __init__(self, spans: list[tuple[float, float]]) -> None:
        self.spans = spans

    def split(self, samples: np.ndarray) -> list[AudioChunk]:
        return [chunk(s, n) for s, n in self.spans]


def test_a_chunk_over_the_limit_is_split_into_two_pieces_matching_two_segments() -> None:
    cuts = [Cut(0, 0.0, 5.0), Cut(1, 5.0, 8.0)]
    counts = rerun_vad(Scripted([(0.0, 8.0)]), np.zeros(8 * SR, dtype=np.float32), cuts, chunk_max_s=5.0)
    assert counts == VadCounts(0, 0)
    unsplit = rerun_vad(Scripted([(0.0, 8.0)]), np.zeros(8 * SR, dtype=np.float32), cuts, chunk_max_s=30.0)
    assert unsplit == VadCounts(1, 2)  # without the limit the 8 s chunk matches neither segment
