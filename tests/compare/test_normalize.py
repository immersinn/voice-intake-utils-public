# SPDX-License-Identifier: AGPL-3.0-or-later
"""Normalization for comparison (design D7, D8)."""

import pytest

from voiceintake.compare.normalize import (
    NormToken,
    RawWord,
    english_normalizer,
    normalize_text,
    normalize_words,
    raw_words,
)


def norms(text: str) -> list[str]:
    return [t.norm for t in normalize_words(raw_words({"text": text}))]


def test_case_and_punctuation_normalize_equal() -> None:
    assert norms("OpenSpec, then") == norms("openspec then") == ["openspec", "then"]


def test_raw_text_is_preserved_through_raw_index() -> None:
    words = raw_words({"text": "OpenSpec, then"})
    tokens = normalize_words(words)
    assert [words[t.raw_index].text for t in tokens] == ["OpenSpec,", "then"]


def test_filler_and_punctuation_are_dropped_but_kept_raw() -> None:
    words = raw_words({"text": "so uh ... push"})
    tokens = normalize_words(words)
    assert [t.norm for t in tokens] == ["so", "push"]
    assert [t.raw_index for t in tokens] == [0, 3]
    assert [w.text for w in words] == ["so", "uh", "...", "push"]


def test_multi_token_normalization_keeps_raw_index() -> None:
    tokens = normalize_words([RawWord("go", None, None), RawWord("it's", None, None)])
    assert tokens == [NormToken("go", 0), NormToken("it", 1), NormToken("is", 1)]


def test_british_spelling_map_applied() -> None:
    assert norms("colour") == ["color"]


def test_words_list_preferred_with_timing() -> None:
    seg = {"text": "ignored text", "words": [{"start": 0.0, "end": 0.5, "text": " Hello "}, {"text": "  "}]}
    assert raw_words(seg) == [RawWord("Hello", 0.0, 0.5)]


def test_text_used_when_words_missing_or_empty() -> None:
    assert raw_words({"text": "a  b", "words": []}) == [RawWord("a", None, None), RawWord("b", None, None)]
    assert raw_words({"text": "a b"}) == [RawWord("a", None, None), RawWord("b", None, None)]
    assert raw_words({"text": "a", "words": [{"text": " "}]}) == [RawWord("a", None, None)]
    assert raw_words({"text": None, "words": [{"text": None}]}) == []  # JSON null is no text, not "None"


def test_a_words_entry_with_several_words_is_split_without_timestamps() -> None:
    """Production Parakeet transcripts hold the whole segment in one `words` entry (design row 52)."""
    seg = {"text": "push the branch", "words": [{"start": 0.0, "end": 3.0, "text": " push the  branch"}]}
    assert raw_words(seg) == [RawWord("push", None, None), RawWord("the", None, None), RawWord("branch", None, None)]
    mixed = {"words": [{"start": 0.0, "end": 0.4, "text": "push"}, {"start": 0.4, "end": 1.0, "text": "the branch"}]}
    assert raw_words(mixed) == [RawWord("push", 0.0, 0.4), RawWord("the", None, None), RawWord("branch", None, None)]
    assert raw_words({}) == []


def test_normalize_text_formatting_equivalence() -> None:
    assert normalize_text("twenty five") == normalize_text("25")
    assert normalize_text("Hello, World") == "hello world"


def test_normalizer_is_cached() -> None:
    assert english_normalizer() is english_normalizer()


def test_word_timestamps_are_numbers_or_refused() -> None:
    """A timestamp that is not a number fails here, inside alignment's error handling (Copilot, PR 25)."""
    assert raw_words({"words": [{"start": 1, "end": 2, "text": "a"}]}) == [RawWord("a", 1.0, 2.0)]
    for bad in ("bad", True, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="not a number"):
            raw_words({"words": [{"start": bad, "end": 2.0, "text": "a"}]})
