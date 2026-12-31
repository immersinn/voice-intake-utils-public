# SPDX-License-Identifier: AGPL-3.0-or-later
"""Word lists and the glossary match behind the span classes `minor`, `filler` and `domain_term` (design D8)."""

import importlib
from collections.abc import Sequence
from importlib import resources
from typing import Any

# A fixed list of function words in normalized form (lower case, no apostrophe). The normalizer expands contractions
# ("it's" -> "it is", "don't" -> "do not"), so a contraction never reaches this list and the expansion parts (is, am,
# are, will, would, have, not, us) are listed instead: "it's" against "it" then differs by one function word.
FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        # articles and determiners
        "a", "an", "the", "this", "that", "these", "those",
        # prepositions
        "of", "to", "in", "on", "at", "for", "with", "from", "by", "as", "into", "about",
        # conjunctions
        "and", "or", "but", "so", "if", "than", "then",
        # pronouns
        "i", "you", "we", "they", "he", "she", "it", "me", "him", "her", "them", "us",
        # auxiliaries and the parts contractions expand to
        "is", "am", "are", "was", "were", "be", "been", "do", "does", "did", "have", "has", "had",
        "will", "would", "not",
    }
)  # fmt: skip

# Hesitation tokens that the Whisper normalizer does not remove (it drops hmm, mm, mhm, mmm, uh and um), as they look
# after normalization.
FILLER_TOKENS: frozenset[str] = frozenset({"er", "erm", "ah", "eh", "hm", "huh", "uhm", "mhmm", "mmhmm", "uhhuh"})

# Two-word discourse fillers, as normalized tokens (gate M3, design row 51). Single words such as "like" or "so" are not
# here: they are often content.
FILLER_PHRASES: tuple[tuple[str, ...], ...] = (("you", "know"), ("i", "mean"))


def strip_fillers(tokens: Sequence[str]) -> tuple[str, ...]:
    """The tokens without hesitation tokens and without the two-word discourse fillers."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        phrase = next((p for p in FILLER_PHRASES if tuple(tokens[i : i + len(p)]) == p), None)
        if phrase is not None:
            i += len(phrase)
            continue
        if tokens[i] not in FILLER_TOKENS:
            out.append(tokens[i])
        i += 1
    return tuple(out)


# Design D8: a fuzzy glossary match is a rapidfuzz ratio of at least 85.
GLOSSARY_MIN_RATIO = 85
# A fuzzy hit that is only the term with one of these endings added or removed is not a match (design row 48).
INFLECTION_ENDINGS = ("ers", "ing", "es", "ed", "er", "s", "d")
MIN_STEM = 3

_GLOSSARY_FILE = "glossary.txt"


def load_glossary() -> tuple[str, ...]:
    """The glossary terms in file order; blank lines and `#` comment lines are skipped."""
    text = resources.files("voiceintake.compare").joinpath(_GLOSSARY_FILE).read_text(encoding="utf-8")
    lines = (line.strip() for line in text.splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


def glossary_match(span_tokens: Sequence[str], terms: Sequence[str]) -> bool:
    """True when one model's normalized span tokens contain a glossary term.

    `terms` are normalized by the caller, each a space-joined string. A term matches exactly when its tokens occur
    contiguously in the span or equal the span joined without spaces. Otherwise it matches fuzzily when `fuzz.ratio` of
    the term and the joined text of a contiguous window of the span reaches `GLOSSARY_MIN_RATIO`; the window holds as
    many tokens as the term has, or one more or one less, so a span longer than the term can still match.
    """
    tokens = [t for t in span_tokens if t]
    if not tokens:
        return False
    fuzz: Any = None
    for term in terms:
        term_tokens = term.split()
        count = len(term_tokens)
        if count == 0:
            continue
        if _contains(tokens, term_tokens) or "".join(tokens) == "".join(term_tokens):
            return True
        if fuzz is None:
            fuzz = importlib.import_module("rapidfuzz.fuzz")
        # term-sized windows that are only an inflection of the term; a wider or narrower window overlapping one is no
        # match either, or a neighbouring word would get "agent harnesses" past the rule (Copilot round 2 on PR 25)
        inflected = [s for s in range(len(tokens) - count + 1) if _inflection(tokens[s : s + count], term_tokens)]
        for size in (count - 1, count, count + 1):
            for start in range(len(tokens) - size + 1) if size > 0 else ():
                end = start + size
                if any(start < s + count and s < end for s in inflected):
                    continue
                if fuzz.ratio(term, " ".join(tokens[start:end])) >= GLOSSARY_MIN_RATIO:
                    return True
    return False


def _stems(word: str) -> set[str]:
    """The word itself and the word with each English ending removed (a stem keeps at least MIN_STEM letters)."""
    out = {word}
    for ending in INFLECTION_ENDINGS:
        if ending == "s" and word.endswith("ss"):  # "harness", "postgress": a doubled s is not a plural ending
            continue
        if word.endswith(ending) and len(word) - len(ending) >= MIN_STEM:
            out.add(word[: -len(ending)])
    return out


def _inflection(window: Sequence[str], term_tokens: Sequence[str]) -> bool:
    """True when a fuzzy hit is only the term with an English ending changed ("recorded" for "recorder", row 48)."""
    if len(window) != len(term_tokens) or list(window) == list(term_tokens):
        return False
    return all(_stems(w) & _stems(t) for w, t in zip(window, term_tokens, strict=True))


def _contains(tokens: Sequence[str], needle: Sequence[str]) -> bool:
    n = len(needle)
    return any(list(tokens[i : i + n]) == list(needle) for i in range(len(tokens) - n + 1))
