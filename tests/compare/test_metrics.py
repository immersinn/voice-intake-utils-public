# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reference-free metrics: leave-one-out votes, WER, unanimity, spans, pathology, confidence, runtime (design D9)."""

import json
from collections.abc import Mapping, Sequence
from types import MappingProxyType

import pytest

from voiceintake.compare import metrics as m
from voiceintake.compare.align import Column, align_segment
from voiceintake.compare.aligned import SegmentAlignment, Span
from voiceintake.compare.normalize import NormToken

INT8 = "parakeet-tdt-0.6b-v3-int8"
FP32 = "parakeet-tdt-0.6b-v3-fp32"
FLUID = "fluid-speech-pro"
WHISPER = "whisper-large-v3"
QWEN = "qwen3-asr-1.7b"
GRANITE = "granite-speech-5.0-2b"
FAMILIES = {
    INT8: "parakeet",
    FP32: "parakeet",
    FLUID: "parakeet",
    WHISPER: "whisper",
    QWEN: "qwen3-asr",
    GRANITE: "granite",
}
MODELS = list(FAMILIES)


def col(**cells: str | None) -> Column:
    full = {k: (NormToken(v, 0) if v is not None else None) for k, v in zip(MODELS, cells.values(), strict=True)}
    return Column(MappingProxyType(full), 0, None)


def column(values: Sequence[str | None]) -> Column:
    return col(**{f"m{i}": v for i, v in enumerate(values)})


def segment(
    words: Mapping[str, str],
    rid: str = "r1",
    idx: int = 0,
    logprob: Mapping[str, float | None] | None = None,
    nsp: Mapping[str, float | None] | None = None,
    text: Mapping[str, str] | None = None,
) -> SegmentAlignment:
    tokens = {k: tuple(NormToken(w, i) for i, w in enumerate(words[k].split())) for k in MODELS}
    return SegmentAlignment(
        recording_id=rid,
        segment=idx,
        start=0.0,
        end=1.0,
        text=text or {k: words[k] for k in MODELS},
        raw={k: () for k in MODELS},
        tokens=tokens,
        columns=tuple(align_segment(tokens, INT8)),
        avg_logprob=logprob or dict.fromkeys(MODELS),
        no_speech_prob=nsp or dict.fromkeys(MODELS),
    )


def same(s: str) -> dict[str, str]:
    return dict.fromkeys(MODELS, s)


def span(
    seg: SegmentAlignment,
    n: int,
    cls: str,
    tags: tuple[str, ...],
    first: int,
    last: int,
    norms: Mapping[str, tuple[str, ...]] | None = None,
) -> Span:
    return Span(
        id=f"{seg.recording_id}:{seg.segment}:{n}",
        recording_id=seg.recording_id,
        segment=seg.segment,
        n=n,
        first_column=first,
        last_column=last,
        start=0.0,
        end=1.0,
        span_class=cls,
        tags=tags,
        texts={},
        norm=norms or {},
        context={},
    )


def vote(values: Sequence[str | None], model: str) -> str | None | bool:
    """Majority value, or False when contested."""
    c = Column(
        MappingProxyType(
            {k: (NormToken(v, 0) if v is not None else None) for k, v in zip(MODELS, values, strict=True)}
        ),
        0,
        None,
    )
    got = m.column_votes(c, model, FAMILIES)
    return False if got is None else got.value


def test_same_family_casts_no_vote() -> None:
    # int8 sees whisper, qwen, granite (one vote each); fp32 and fluid cast none, whatever they say.
    assert vote(["x", "y", "y", "a", "a", "b"], INT8) == "a"


def test_split_family_abstains_and_column_contested_without_qwen_granite_agreement() -> None:
    # For whisper: parakeet members differ, so parakeet abstains; qwen and granite decide.
    assert vote(["a", "b", "a", "w", "q", "q"], WHISPER) == "q"
    assert vote(["a", "b", "a", "w", "q", "g"], WHISPER) is False


def test_two_vote_minimum() -> None:
    # Only the parakeet vote remains (qwen abstains is impossible alone), so use a one-family-left case.
    c = Column(MappingProxyType({INT8: NormToken("a", 0), WHISPER: NormToken("a", 0)}), 0, None)
    assert m.column_votes(c, INT8, {INT8: "parakeet", WHISPER: "whisper"}) is None


def test_no_value_over_half() -> None:
    assert vote(["a", "a", "a", "w", "q", "g"], INT8) is False  # three single votes, no majority
    assert vote(["a", "a", "a", "w", "w", "g"], INT8) == "w"


def test_majority_on_gap_value() -> None:
    assert vote(["x", "x", "x", None, None, "z"], FP32) is None  # gap majority returns value None


def test_contested_models_and_span_helper() -> None:
    c = column(["a", "b", "a", "w", "q", "g"])
    assert WHISPER in m.contested_models(c, FAMILIES)
    seg = segment(same("one two"))
    clean = span(seg, 0, "minor", (), 0, 1)
    assert m.span_contested_for(seg, clean, FAMILIES) == []
    split = segment({**same("one two"), WHISPER: "one a", QWEN: "one b", GRANITE: "one c", FLUID: "one d"})
    assert m.span_contested_for(split, span(split, 0, "minor", (), 1, 1), FAMILIES) == sorted(
        m.contested_models(split.columns[1], FAMILIES)
    )
    assert m.span_contested_for(split, span(split, 0, "minor", (), 1, 1), FAMILIES)


def test_pairwise_wer_known_distance() -> None:
    seg = segment({**same("a b c d"), WHISPER: "a x c"})
    block = m.recording_metrics([seg], [], FAMILIES, INT8)
    assert block["pairwise_wer"][INT8][WHISPER] == 0.5  # one substitution, one deletion over 4
    assert block["pairwise_wer"][WHISPER][INT8] == round(2 / 3, 6)
    assert INT8 not in block["pairwise_wer"][INT8]


def test_wer_none_when_reference_empty() -> None:
    seg = segment({**same(""), WHISPER: "a"})
    block = m.recording_metrics([seg], [], FAMILIES, INT8)
    assert block["pairwise_wer"][INT8][WHISPER] is None
    assert block["spans"]["per_1000_baseline_words"]["minor"] is None


def test_unanimity_counts_all_six() -> None:
    seg = segment({**same("a b c"), WHISPER: "a x c"})
    u = m.recording_metrics([seg], [], FAMILIES, INT8)["unanimity"]
    assert u == {"columns": 3, "unanimous": 2, "rate": round(2 / 3, 6)}


def test_unanimity_rate_none_without_columns() -> None:
    assert m.recording_metrics([], [], FAMILIES, INT8)["unanimity"]["rate"] is None


def test_loo_majority_counts() -> None:
    # Candidate inserts a word against a majority of gaps; whisper is the odd one.
    seg = segment({**same("a b"), WHISPER: "a x b"})
    loo = m.recording_metrics([seg], [], FAMILIES, INT8)["loo_majority"]
    assert loo[WHISPER] == {
        "majority_columns": 3,
        "disagreements": 1,
        "per_100": round(100 / 3, 6),
        "contested_columns": 0,
    }
    assert loo[INT8]["disagreements"] == 0
    assert loo[INT8]["majority_columns"] == 3


def test_loo_contested_counted() -> None:
    seg = segment({**same("a"), WHISPER: "w", QWEN: "q", GRANITE: "g"})
    loo = m.recording_metrics([seg], [], FAMILIES, INT8)["loo_majority"]
    assert loo[INT8] == {"majority_columns": 0, "disagreements": 0, "per_100": None, "contested_columns": 1}


def test_quantization_present_and_absent() -> None:
    seg = segment({**same("a b c d"), FP32: "a b x d"})
    sp = [
        span(seg, 0, "minor", (), 2, 2, {INT8: ("c",), FP32: ("x",)}),
        span(seg, 1, "minor", (), 0, 0, {INT8: ("a",), FP32: ("a",)}),
    ]
    q = m.recording_metrics([seg], sp, FAMILIES, INT8)["quantization"]
    assert q == {"wer_fp32_vs_int8": 0.25, "wer_int8_vs_fp32": 0.25, "spans_differing": 1}


def test_quantization_ignores_filler_only_differences() -> None:
    """Design row 54: casing, punctuation and fillers do not count (Copilot round 2 on PR 25)."""
    seg = segment({**same("a b c d"), FP32: "a b x d"})
    sp = [
        span(seg, 0, "filler", (), 0, 0, {INT8: ("er",), FP32: ()}),  # a filler-only span
        span(
            seg, 1, "material", (), 1, 2, {INT8: ("b", "you", "know", "c"), FP32: ("b", "c")}
        ),  # only a filler differs
        span(seg, 2, "minor", (), 2, 2, {INT8: ("c",), FP32: ("x",)}),
    ]
    assert m.recording_metrics([seg], sp, FAMILIES, INT8)["quantization"]["spans_differing"] == 1


def test_quantization_absent_without_both_keys() -> None:
    fams = {INT8: "parakeet", WHISPER: "whisper"}
    toks = {INT8: (NormToken("a", 0),), WHISPER: (NormToken("a", 0),)}
    seg = SegmentAlignment(
        "r", 0, 0.0, 1.0, {INT8: "a", WHISPER: "a"}, {INT8: (), WHISPER: ()}, toks, tuple(align_segment(toks, INT8)),
        {INT8: None, WHISPER: None}, {INT8: None, WHISPER: None},
    )  # fmt: skip
    block = m.recording_metrics([seg], [], fams, INT8)
    assert "quantization" not in block


def test_span_counts_include_zero_classes() -> None:
    seg = segment(same("a b c d"))
    sp = [span(seg, 0, "minor", ("domain_term",), 0, 0), span(seg, 1, "minor", (), 1, 1)]
    s = m.recording_metrics([seg], sp, FAMILIES, INT8)["spans"]
    assert s["total"] == 2
    assert s["by_class"] == {"formatting": 0, "filler": 0, "minor": 2, "material": 0}
    assert s["by_tag"] == {"domain_term": 1, "hallucination_suspect": 0}
    assert s["per_1000_baseline_words"]["minor"] == 500.0
    assert s["per_1000_baseline_words"]["material"] == 0.0


def test_pathology_kinds() -> None:
    segs = [
        segment({**same("one two three four"), WHISPER: ""}, idx=0),  # empty
        segment({**same("one two three four"), QWEN: "one two three four " * 3}, idx=1),  # ngram loop + outlier
        segment({**same("one two three four"), GRANITE: "ok " + "z" * 15}, idx=2),  # char run
        segment(
            {**same("one two three four"), FLUID: ""},
            idx=3,
            text={**same("one two three four"), FLUID: "uh uh uh uh uh uh uh"},
        ),  # filler loop seen on raw text only
    ]
    block = m.recording_metrics(segs, [], FAMILIES, INT8)
    p = block["pathology"]
    assert p[WHISPER]["empty"] == 1
    assert p[WHISPER]["length_outlier"] == 0  # an empty segment is flagged once, as empty
    assert p[QWEN]["ngram_loop"] == 1
    assert p[QWEN]["length_outlier"] == 1
    assert p[GRANITE]["char_run"] == 1
    assert p[FLUID]["ngram_loop"] == 1
    assert p[FLUID]["empty"] == 1
    assert p[FLUID]["length_outlier"] == 0
    assert p[FLUID]["total"] == 2
    assert p[INT8]["total"] == 0
    assert (
        block["char_run_distribution"][GRANITE] == {"1": 2, "15": 1} or "15" in block["char_run_distribution"][GRANITE]
    )
    keys = list(block["char_run_distribution"][INT8])
    assert keys == sorted(keys, key=int)
    result = m.run_metrics({"r1": (segs, [])}, FAMILIES, INT8, {})
    locs = result["pathology_locations"]
    assert {"recording_id": "r1", "segment": 2, "model": GRANITE, "kind": "char_run"} in locs
    assert locs == sorted(locs, key=lambda x: (x["recording_id"], x["segment"], x["model"], x["kind"]))


def test_confidence_only_for_models_with_values() -> None:
    lp = {**dict.fromkeys(MODELS), WHISPER: -0.5, QWEN: None}
    ns = {**dict.fromkeys(MODELS), WHISPER: 0.7, GRANITE: 0.1}
    segs = [
        segment(same("a"), idx=0, logprob=lp, nsp=ns),
        segment(same("a"), idx=1, logprob={**lp, WHISPER: -1.5}, nsp=ns),
    ]
    conf = m.recording_metrics(segs, [], FAMILIES, INT8)["confidence"]
    assert set(conf) == {WHISPER, GRANITE}
    assert conf[WHISPER]["segments"] == 2
    assert conf[WHISPER]["mean_avg_logprob"] == -1.0
    assert conf[WHISPER]["p10_avg_logprob"] is not None
    assert conf[WHISPER]["no_speech_over_0_6"] == 2
    assert conf[GRANITE] == {
        "segments": 0,
        "mean_avg_logprob": None,
        "p10_avg_logprob": None,
        "non_finite_avg_logprob": 0,
        "no_speech_over_0_6": 0,
    }


def test_non_finite_logprobs_are_counted_not_averaged() -> None:
    """faster-whisper can report -inf; the mean stays finite and metrics.json stays strict JSON."""
    lp = dict.fromkeys(MODELS)
    segs = [
        segment(same("a"), idx=0, logprob={**lp, WHISPER: -0.5, QWEN: float("nan")}),
        segment(same("a"), idx=1, logprob={**lp, WHISPER: float("-inf")}),
    ]
    conf = m.recording_metrics(segs, [], FAMILIES, INT8)["confidence"]
    assert conf[WHISPER]["segments"] == 1 and conf[WHISPER]["mean_avg_logprob"] == -0.5
    assert conf[WHISPER]["non_finite_avg_logprob"] == 1
    assert conf[QWEN]["segments"] == 0 and conf[QWEN]["non_finite_avg_logprob"] == 1
    json.dumps(m.run_metrics({"r": (segs, [])}, FAMILIES, INT8, {}), allow_nan=False)


def test_confidence_single_value_p10_is_the_value() -> None:
    seg = segment(same("a"), logprob={**dict.fromkeys(MODELS), WHISPER: -0.25})
    conf = m.recording_metrics([seg], [], FAMILIES, INT8)["confidence"]
    assert conf[WHISPER]["p10_avg_logprob"] == -0.25


def test_runtime_from_pairs() -> None:
    pairs = {
        WHISPER: {
            "r1": {
                "status": "done",
                "processing_s": 10.0,
                "audio_s": 20.0,
                "peak_rss_mb": 100.0,
                "truncated_cuts": [1],
            },
            "r2": {"status": "done", "processing_s": 5.0, "audio_s": 5.0, "peak_rss_mb": 300.0, "truncated_cuts": []},
            "r3": {"status": "done", "processing_s": 99.0, "audio_s": 1.0, "peak_rss_mb": 1.0, "truncated_cuts": [2]},
            "r4": {"status": "failed"},
        },
        QWEN: {"r1": {"status": "failed"}},
        # a done pair without numeric runtime fields (an older or hand-edited manifest) is left out, not a crash
        GRANITE: {"r1": {"status": "done", "processing_s": 1.0, "audio_s": 2.0, "peak_rss_mb": None}},
    }
    segs = [segment(same("a"), rid="r1"), segment(same("a"), rid="r2")]
    result = m.run_metrics({"r1": (segs[:1], []), "r2": (segs[1:], [])}, FAMILIES, INT8, pairs)
    assert result["runtime"] == {WHISPER: {"rtf": 0.6, "peak_rss_mb": 300.0, "truncated_cuts": 1}}
    assert INT8 not in result["runtime"]


def test_p10_never_falls_below_the_lowest_value() -> None:
    lp = dict.fromkeys(MODELS)
    segs = [segment(same("a"), idx=i, logprob={**lp, WHISPER: v}) for i, v in enumerate((-1.0, -0.5))]
    conf = m.recording_metrics(segs, [], FAMILIES, INT8)["confidence"]
    assert -1.0 <= conf[WHISPER]["p10_avg_logprob"] <= -0.5


def test_overall_is_summed_counts_not_mean_of_rates() -> None:
    big = segment({**same("a b c d e f g h i j"), WHISPER: "a b c d e f g h i x"}, rid="big")
    small = segment({**same("a"), WHISPER: "x"}, rid="small")
    result = m.run_metrics({"big": ([big], []), "small": ([small], [])}, FAMILIES, INT8, {})
    assert result["per_recording"]["big"]["pairwise_wer"][INT8][WHISPER] == 0.1
    assert result["per_recording"]["small"]["pairwise_wer"][INT8][WHISPER] == 1.0
    assert result["overall"]["pairwise_wer"][INT8][WHISPER] == round(2 / 11, 6)
    assert result["overall"]["words"][INT8] == 11
    assert result["overall"]["unanimity"] == {"columns": 11, "unanimous": 9, "rate": round(9 / 11, 6)}
    assert result["overall"]["char_run_distribution"][INT8] == {"1": 2}


def test_run_metrics_empty() -> None:
    result = m.run_metrics({}, FAMILIES, INT8, {})
    assert result["per_recording"] == {}
    assert result["overall"]["words"] == dict.fromkeys(MODELS, 0)
    assert result["pathology_locations"] == []


def test_thresholds_constant() -> None:
    assert m.THRESHOLDS == {
        "merge_gap": 2,
        "loop_ngram": 3,
        "loop_min_repeats": 3,
        "repeated_char_min": 12,
        "length_low": 0.5,
        "length_high": 1.5,
        "no_speech_threshold": 0.6,
        "context_words": 12,
    }


def test_deterministic_and_text_free() -> None:
    sentinel = "zebracorn"
    words = {**same(f"{sentinel} b c"), WHISPER: f"{sentinel} x c"}
    seg = segment(words, logprob={**dict.fromkeys(MODELS), WHISPER: -0.5})
    sp = span(seg, 0, "minor", ("domain_term",), 1, 1)
    first = m.run_metrics({"r1": ([seg], [sp])}, FAMILIES, INT8, {})
    second = m.run_metrics({"r1": ([seg], [sp])}, FAMILIES, INT8, {})
    assert json.dumps(first) == json.dumps(second)
    assert sentinel not in json.dumps(first)
    assert list(first["overall"]["words"]) == MODELS
    assert list(first["overall"]["spans"]["by_class"]) == ["formatting", "filler", "minor", "material"]
    assert pytest.approx(first["overall"]["pairwise_wer"][INT8][WHISPER]) == round(1 / 3, 6)
