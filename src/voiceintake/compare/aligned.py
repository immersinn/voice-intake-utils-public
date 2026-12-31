# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared data of the evaluation core: one aligned segment and one discrepancy span (design D7, D8).

`spans.py` builds both from a run's hypotheses; `metrics.py` reads them. Pure data, no compare-extra import.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from voiceintake.compare.align import Column
from voiceintake.compare.normalize import NormToken, RawWord

# Span classes, in the order the rules are tried (spec "Discrepancy spans").
CLASS_FORMATTING = "formatting"
CLASS_FILLER = "filler"
CLASS_MINOR = "minor"
CLASS_MATERIAL = "material"
CLASSES = (CLASS_FORMATTING, CLASS_FILLER, CLASS_MINOR, CLASS_MATERIAL)

TAG_DOMAIN_TERM = "domain_term"
TAG_HALLUCINATION_SUSPECT = "hallucination_suspect"
TAGS = (TAG_DOMAIN_TERM, TAG_HALLUCINATION_SUSPECT)

MERGE_GAP = 2  # two spans separated by at most this many unanimous columns merge into one
CONTEXT_WORDS = 12  # raw words on each side of a span, from the same model's hypothesis (D8)


@dataclass(frozen=True)
class SegmentAlignment:
    """One shared segment (a baseline cut) of one recording, with every model's words and the merged columns.

    Every mapping has the same keys: the run's model keys, baseline first, in a fixed order. `segment` is the 0-based
    index of the cut in the hypothesis files. `avg_logprob` and `no_speech_prob` are None for a model that reports none.
    """

    recording_id: str
    segment: int
    start: float
    end: float
    text: Mapping[str, str]  # each model's raw segment text, as written (pathology flags read it; never logged)
    raw: Mapping[str, tuple[RawWord, ...]]
    tokens: Mapping[str, tuple[NormToken, ...]]
    columns: tuple[Column, ...]
    avg_logprob: Mapping[str, float | None]
    no_speech_prob: Mapping[str, float | None]


@dataclass(frozen=True)
class Span:
    """A discrepancy span: columns `first_column` to `last_column` (inclusive) of one segment's column list.

    `id` is `<recording_id>:<segment>:<n>` with `n` the 0-based index of the span within its segment. `texts` holds each
    model's raw words in the span ("" for a model with only gaps), `norm` its normalized tokens there, and `context` the
    raw text of up to CONTEXT_WORDS words before and after the span in the same model's hypothesis.
    """

    id: str
    recording_id: str
    segment: int
    n: int
    first_column: int
    last_column: int
    start: float
    end: float
    span_class: str
    tags: tuple[str, ...]
    texts: Mapping[str, str]
    norm: Mapping[str, tuple[str, ...]]
    context: Mapping[str, tuple[str, str]]  # (before, after)
