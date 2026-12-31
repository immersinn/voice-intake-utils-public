# SPDX-License-Identifier: AGPL-3.0-or-later
import numpy as np
import pytest

from voiceintake.compare.cuts import build_cuts, check_cut_lengths, cut_bounds, slice_cut, slice_cuts
from voiceintake.compare.engines.base import Cut
from voiceintake.compare.errors import CUT_TOO_LONG, CompareError
from voiceintake.stt.audio import TARGET_RATE

RATE = 16000


def test_build_cuts_in_order() -> None:
    segments = [{"start": 0.5, "end": 2, "text": "x"}, {"start": 3.0, "end": 4.25, "text": "y"}]
    assert build_cuts(segments) == [Cut(0, 0.5, 2.0), Cut(1, 3.0, 4.25)]


def test_build_cuts_empty() -> None:
    assert build_cuts([]) == []


def test_build_cuts_rejects_non_numeric_bounds() -> None:
    with pytest.raises(ValueError, match="segment 1"):
        build_cuts([{"start": 0, "end": 1}, {"start": "a", "end": 2}])


def test_slice_by_bounds() -> None:
    audio = np.arange(5 * RATE, dtype=np.float32)
    piece = slice_cut(audio, Cut(0, 1.0, 2.5))
    assert len(piece) == int(1.5 * RATE)
    assert piece[0] == RATE


def test_bounds_round_like_production_chunk_starts() -> None:
    # production writes start = start_sample / 16000, so rounding gives the sample back exactly
    for sample in (1, 7999, 12345, 80001):
        assert cut_bounds(Cut(0, sample / RATE, (sample + 100) / RATE), 10**6) == (sample, sample + 100)


def test_bounds_clamped_to_the_array() -> None:
    assert cut_bounds(Cut(0, 4.0, 9.0), 5 * RATE) == (4 * RATE, 5 * RATE)
    assert cut_bounds(Cut(0, 7.0, 9.0), 5 * RATE) == (5 * RATE, 5 * RATE)
    assert cut_bounds(Cut(0, -1.0, 1.0), 5 * RATE) == (0, RATE)
    assert cut_bounds(Cut(0, 2.0, 1.0), 5 * RATE) == (2 * RATE, 2 * RATE)  # reversed bounds give an empty slice


def test_slice_cuts_one_per_cut() -> None:
    audio = np.zeros(3 * RATE, dtype=np.float32)
    pieces = slice_cuts(audio, [Cut(0, 0, 1), Cut(1, 1, 3), Cut(2, 5, 6)])
    assert [len(p) for p in pieces] == [RATE, 2 * RATE, 0]


def test_cut_at_the_limit_passes() -> None:
    check_cut_lengths([Cut(0, 0, 30.0), Cut(1, 40, 41)], 30.0)


def test_cut_over_the_limit_fails() -> None:
    with pytest.raises(CompareError) as err:
        check_cut_lengths([Cut(0, 0, 10), Cut(1, 10, 45.5)], 30.0)
    assert err.value.code == CUT_TOO_LONG
    assert "1 of 2" in err.value.message
    assert "longest 35.5" in err.value.message


def test_nonzero_start_cut_exactly_at_the_limit_passes() -> None:
    assert 32.304 - 2.304 > 30.0  # float noise the sample comparison must ignore
    check_cut_lengths([Cut(0, 2.304, 32.304)], 30.0)


def test_cut_one_sample_over_the_limit_fails() -> None:
    with pytest.raises(CompareError) as err:
        check_cut_lengths([Cut(0, 2.304, 32.304 + 1 / TARGET_RATE)], 30.0)
    assert err.value.code == CUT_TOO_LONG
