# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lexicon constants and the glossary match (design D8)."""

from voiceintake.compare.lexicon import (
    FILLER_TOKENS,
    FUNCTION_WORDS,
    GLOSSARY_MIN_RATIO,
    glossary_match,
    load_glossary,
)

TERMS = ["postgres", "sherpa onnx", "agent harness", "uv"]


def test_function_words_shape() -> None:
    assert 50 <= len(FUNCTION_WORDS) <= 70
    assert {"the", "a", "is", "not", "us", "it"} <= FUNCTION_WORDS
    assert all(w == w.lower() and "'" not in w for w in FUNCTION_WORDS)


def test_filler_tokens_exclude_what_the_normalizer_removes() -> None:
    assert {"er", "erm", "huh"} <= FILLER_TOKENS
    assert not FILLER_TOKENS & {"hmm", "mm", "mhm", "mmm", "uh", "um"}


def test_load_glossary() -> None:
    terms = load_glossary()
    assert len(terms) == 35
    assert terms[0] == "VoiceIntake"
    assert "OpenSpec" in terms
    assert "sherpa-onnx" in terms
    assert "agent harness" in terms
    assert not any(t.startswith("#") or not t for t in terms)


def test_exact_token_match() -> None:
    assert glossary_match(["we", "use", "postgres", "here"], TERMS)
    assert glossary_match(["the", "agent", "harness", "runs"], TERMS)


def test_exact_joined_match() -> None:
    assert glossary_match(["sherpaonnx"], ["sherpa onnx"])
    assert glossary_match(["sherpa", "onnx"], ["sherpaonnx"])


def test_fuzzy_match_single_token() -> None:
    assert GLOSSARY_MIN_RATIO == 85
    assert glossary_match(["postgrez"], TERMS)


def test_fuzzy_hit_that_is_only_an_inflection_is_not_a_match() -> None:
    """Design row 48: an English ending added or removed is an ordinary word, not a mishearing of the term."""
    assert not glossary_match(["i", "recorded", "it"], ["recorder"])
    assert not glossary_match(["composed"], ["compose"])
    assert not glossary_match(["whispered"], ["whisper"])
    assert not glossary_match(["recorders"], ["recorder"])
    assert glossary_match(["recorder"], ["recorder"])  # exact still matches
    assert glossary_match(["sherpa", "onyx"], TERMS)  # a mishearing still matches fuzzily
    assert glossary_match(["postgress"], TERMS)  # a doubled s is not a plural ending


def test_fuzzy_window_in_longer_span() -> None:
    assert glossary_match(["a", "big", "postgrez", "database"], TERMS)
    assert glossary_match(["agent", "harnes", "now"], TERMS)
    assert glossary_match(["agentharness", "now"], TERMS)


def test_no_match() -> None:
    assert not glossary_match(["post", "grass"], ["postgres"])
    assert not glossary_match(["hello", "world"], TERMS)


def test_empty_inputs() -> None:
    assert not glossary_match([], TERMS)
    assert not glossary_match(["postgres"], [])
    assert not glossary_match(["postgres"], ["", "  "])
    assert not glossary_match(["", ""], TERMS)


def test_a_neighbouring_word_does_not_get_an_inflection_past_the_rule() -> None:
    """Copilot round 2 on PR 25: a window one word wider must not turn an excluded inflection into a match."""
    assert not glossary_match(["agent", "harnesses"], ["agent harness"])
    assert not glossary_match(["agent", "harnesses", "a"], ["agent harness"])
    assert not glossary_match(["the", "recorded", "it"], ["recorder"])
    assert glossary_match(["agent", "harnes", "now"], ["agent harness"])  # a mishearing still matches
