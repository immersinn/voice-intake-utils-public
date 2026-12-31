# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pathology helpers: raw tokens, loops, character runs, empty and length-outlier models (design row 42)."""

import pytest

from voiceintake.compare.pathology import (
    REPEATED_CHAR_MIN,
    empty_models,
    has_char_run,
    has_ngram_loop,
    length_outliers,
    longest_char_run,
    raw_tokens,
)


def test_raw_tokens_trim_lower_and_keep_fillers() -> None:
    assert raw_tokens('Uh, "Hello," said (Bob)!') == ["uh", "hello", "said", "bob"]


def test_raw_tokens_all_punctuation_kept() -> None:
    assert raw_tokens(". . . . .") == ["."] * 5
    assert raw_tokens("wait ...") == ["wait", "..."]


def test_raw_tokens_empty() -> None:
    assert raw_tokens("") == []
    assert raw_tokens("   \n ") == []


def test_filler_loop_flagged() -> None:
    assert has_ngram_loop(raw_tokens("uh, uh, uh, uh, uh."))


def test_four_fillers_not_flagged() -> None:
    assert not has_ngram_loop(raw_tokens("uh uh uh uh"))


def test_punctuation_loop_flagged() -> None:
    assert has_ngram_loop(raw_tokens(". . . . . ."))


def test_ngram_twice_not_flagged() -> None:
    text = "we went to the shop and then we went to the shop again"
    assert not has_ngram_loop(raw_tokens(text))


def test_ngram_three_times_flagged() -> None:
    assert has_ngram_loop(raw_tokens("a b c x a b c y a b c"))


def test_ngram_short_input() -> None:
    assert not has_ngram_loop([])
    assert not has_ngram_loop(["a", "b"])


def test_char_run_boundaries() -> None:
    assert has_char_run("!" * REPEATED_CHAR_MIN)
    assert not has_char_run("!" * (REPEATED_CHAR_MIN - 1))
    assert has_char_run("!" * (REPEATED_CHAR_MIN + 5))
    assert has_char_run("so " + "a" * 20 + " end")


def test_char_run_custom_threshold_and_case() -> None:
    assert has_char_run("aaaa", threshold=4)
    assert longest_char_run("aAaA") == 1


def test_char_run_ignores_whitespace() -> None:
    assert longest_char_run("") == 0
    assert longest_char_run("   \n\t") == 0
    assert longest_char_run("ab  cc ddd") == 3
    assert not has_char_run(" " * 40)


def test_empty_models_majority_rule() -> None:
    assert empty_models({"a": 5, "b": 0, "c": 4, "d": 6}) == {"b"}
    assert empty_models({"a": 0, "b": 0, "c": 0, "d": 6}) == set()


def test_empty_models_half_is_not_enough() -> None:
    assert empty_models({"a": 0, "b": 3, "c": 0}) == set()
    assert empty_models({"a": 0, "b": 3}) == {"a"}


def test_empty_models_edges() -> None:
    assert empty_models({}) == set()
    assert empty_models({"a": 0}) == set()
    assert empty_models({"a": 1, "b": 2}) == set()


def test_length_outliers_boundaries() -> None:
    # median of 10, 10, 10, 5, 15 is 10: exactly 50 % and 150 % are not flagged
    assert length_outliers({"a": 10, "b": 10, "c": 10, "d": 5, "e": 15}) == set()
    assert length_outliers({"a": 10, "b": 10, "c": 10, "d": 4, "e": 16}) == {"d", "e"}


def test_length_outliers_even_count_uses_mean_of_middle() -> None:
    # median of 4, 8, 12, 40 is 10
    assert length_outliers({"a": 4, "b": 8, "c": 12, "d": 40}) == {"a", "d"}


def test_length_outliers_zero_median_and_empty() -> None:
    assert length_outliers({"a": 0, "b": 0, "c": 9}) == set()
    assert length_outliers({}) == set()


@pytest.mark.parametrize("counts", [{"a": 7}, {"a": 7, "b": 7}])
def test_length_outliers_equal_counts(counts: dict[str, int]) -> None:
    assert length_outliers(counts) == set()
