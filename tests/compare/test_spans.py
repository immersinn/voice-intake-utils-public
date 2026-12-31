# SPDX-License-Identifier: AGPL-3.0-or-later
"""Discrepancy spans (design D6, D8; spec "Discrepancy spans")."""

import json
from pathlib import Path
from typing import Any

import pytest

from voiceintake.compare.aligned import CONTEXT_WORDS, SegmentAlignment, Span
from voiceintake.compare.spans import (
    _one_edit_function_words,
    align_recording,
    find_spans,
    glossary_terms,
    span_record,
    write_spans,
)

REC = "rec1"


def hyp(*texts: str, words: list[list[dict[str, Any]]] | None = None, logprob: float | None = -0.2) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    for i, text in enumerate(texts):
        seg: dict[str, Any] = {
            "start": 10.0 * i,
            "end": 10.0 * i + 9.0,
            "text": text,
            "avg_logprob": logprob,
            "no_speech_prob": None,
        }
        if words is not None:
            seg["words"] = words[i]
        segments.append(seg)
    return {"segments": segments}


def spans_of(hyps: dict[str, dict[str, Any]], terms: tuple[str, ...] = ()) -> list[Span]:
    return find_spans(align_recording(REC, hyps, "base"), terms)


def two(base: str, other: str, terms: tuple[str, ...] = ()) -> list[Span]:
    return spans_of({"base": hyp(base), "m1": hyp(other)}, terms)


def test_align_recording_fields_and_key_order() -> None:
    hyps = {"m1": hyp("a b"), "base": hyp("a b c"), "m2": hyp("a b c", logprob=None)}
    segs = align_recording(REC, hyps, "base")
    assert len(segs) == 1
    seg = segs[0]
    assert list(seg.text) == ["base", "m1", "m2"]
    assert (seg.recording_id, seg.segment, seg.start, seg.end) == (REC, 0, 0.0, 9.0)
    assert seg.text["base"] == "a b c"
    assert seg.avg_logprob == {"base": -0.2, "m1": -0.2, "m2": None}
    assert seg.no_speech_prob["m1"] is None
    assert [w.text for w in seg.raw["m1"]] == ["a", "b"]


def test_align_recording_errors_are_text_free() -> None:
    with pytest.raises(ValueError, match="segment counts differ") as info:
        align_recording(REC, {"base": hyp("secret one", "two"), "m1": hyp("secret one")}, "base")
    assert "secret" not in str(info.value)
    with pytest.raises(ValueError, match="baseline"):
        align_recording(REC, {"m1": hyp("a")}, "base")


def test_identical_hypotheses_have_no_spans() -> None:
    assert two("push the branch", "Push the branch.") == []
    assert find_spans([], ()) == []


def test_number_formatting_is_formatting() -> None:
    (span,) = two("we have twenty five notes", "we have 25 notes")
    assert span.span_class == "formatting"
    assert span.texts == {"base": "twenty five", "m1": "25"}


def test_content_word_substitution_is_material_and_domain_term() -> None:
    hyps = {"base": hyp("use postgres now"), "m1": hyp("use post grass now"), "m2": hyp("use postgres now")}
    (span,) = spans_of(hyps, ("postgres",))
    assert span.span_class == "material"
    assert span.tags == ("domain_term",)
    assert span.texts["m1"] == "post grass"


def test_adjacent_disagreements_one_unanimous_word_apart_merge() -> None:
    (span,) = two("alpha one beta", "gamma one delta")
    assert span.texts == {"base": "alpha one beta", "m1": "gamma one delta"}
    assert (span.first_column, span.last_column) == (0, 2)


def test_two_unanimous_words_apart_still_merge_and_three_do_not() -> None:
    assert len(two("alpha one two beta", "gamma one two delta")) == 1
    spans = two("alpha one two three beta", "gamma one two three delta")
    assert [s.id for s in spans] == [f"{REC}:0:0", f"{REC}:0:1"]


def test_filler_only_difference_is_filler() -> None:
    (span,) = two("so er push it", "so push it")
    assert span.span_class == "filler"
    assert span.norm == {"base": ("er",), "m1": ()}


def test_a_lone_discourse_phrase_is_filler_and_not_a_suspect() -> None:
    """Gate M3: "you know" in one model alone is a filler, auto-resolved, not a suspected hallucination (row 51)."""
    hyps = {"base": hyp("push it"), "m1": hyp("push it"), "m2": hyp("you know push it")}
    (span,) = spans_of(hyps)
    assert span.span_class == "filler"
    assert span.tags == ()


def test_i_mean_is_a_filler_but_know_alone_is_not() -> None:
    (span,) = two("I mean push it", "push it")
    assert span.span_class == "filler"
    (span,) = two("you know it", "it")
    assert span.span_class == "filler"
    (span,) = two("I know it", "it")
    assert span.span_class == "material"


def test_one_function_word_missing_is_minor() -> None:
    (span,) = two("push the branch", "push branch")
    assert span.span_class == "minor"


def test_function_word_substitution_is_minor() -> None:
    (span,) = two("push the branch", "push a branch")
    assert span.span_class == "minor"


def test_two_function_words_missing_is_material() -> None:
    (span,) = two("push it to the branch", "push branch")
    assert span.span_class == "material"


def test_content_word_missing_is_material() -> None:
    (span,) = two("push the new branch", "push the branch")
    assert span.span_class == "material"


def test_whole_segment_empty_in_one_model_is_material() -> None:
    (span,) = two("the", "")
    assert span.span_class == "material"
    assert span.texts == {"base": "the", "m1": ""}
    assert TAG_HALLUCINATION in span.tags


TAG_HALLUCINATION = "hallucination_suspect"


def test_a_one_column_difference_inside_a_one_entry_segment_shows_only_that_word() -> None:
    """Gate M3 spans 2 to 4: a Parakeet segment whose `words` is one entry must not show the whole segment (row 52)."""
    whole = "we push the branch today and then we merge it"
    base = hyp(whole, words=[[{"start": 0.0, "end": 9.0, "text": whole}]])
    others = {"m1": hyp(whole.replace("the ", "")), "m2": hyp(whole.replace("the ", ""))}
    (span,) = spans_of({"base": base, **others})
    assert span.span_class == "minor"
    assert span.texts == {"base": "the", "m1": "", "m2": ""}
    assert (span.start, span.end) == (0.0, 9.0)  # no word timestamps anywhere: the segment bounds


def test_hallucination_suspect_when_one_model_inserts_alone() -> None:
    hyps = {"base": hyp("push it"), "m1": hyp("push it please thank you"), "m2": hyp("push it")}
    (span,) = spans_of(hyps)
    assert span.tags == (TAG_HALLUCINATION,)
    assert span.texts == {"base": "", "m1": "please thank you", "m2": ""}
    assert span.span_class == "material"


def test_two_models_inserting_is_not_a_suspect() -> None:
    hyps = {"base": hyp("push it"), "m1": hyp("push it now"), "m2": hyp("push it now")}
    (span,) = spans_of(hyps)
    assert span.tags == ()


def test_domain_and_suspect_tags_sort() -> None:
    hyps = {"base": hyp("use it"), "m1": hyp("use it postgres"), "m2": hyp("use it")}
    (span,) = spans_of(hyps, ("postgres",))
    assert span.tags == ("domain_term", "hallucination_suspect")


def test_time_range_from_word_timestamps() -> None:
    words_base = [[{"text": "a", "start": 1.0, "end": 1.5}, {"text": "big", "start": 1.5, "end": 2.0}]]
    words_m1 = [[{"text": "a", "start": 1.0, "end": 1.4}, {"text": "bag", "start": 1.6, "end": 2.5}]]
    hyps = {"base": hyp("a big", words=words_base), "m1": hyp("a bag", words=words_m1)}
    (span,) = spans_of(hyps)
    assert (span.start, span.end) == (1.5, 2.5)


def test_time_range_falls_back_to_segment_bounds() -> None:
    hyps = {"base": hyp("zero", "a big thing"), "m1": hyp("zero", "a bag thing")}
    (span,) = spans_of(hyps)
    assert span.segment == 1
    assert (span.start, span.end) == (10.0, 19.0)


def test_time_range_with_partial_timestamps() -> None:
    base = [[{"text": "a", "start": 0.5, "end": 1.0}, {"text": "big", "start": None, "end": 3.0}]]
    other = [[{"text": "a", "start": 0.5, "end": 1.0}, {"text": "bag", "start": 1.5, "end": None}]]
    hyps = {"base": hyp("a big", words=base), "m1": hyp("a bag", words=other)}
    (span,) = spans_of(hyps)
    assert (span.start, span.end) == (1.5, 3.0)


def test_span_ids_number_within_segment_in_column_order() -> None:
    hyps = {
        "base": hyp("one a two three four b five six seven c eight", "x a y"),
        "m1": hyp("one z two three four q five six seven r eight", "x b y"),
    }
    spans = spans_of(hyps)
    assert [s.id for s in spans] == [f"{REC}:0:0", f"{REC}:0:1", f"{REC}:0:2", f"{REC}:1:0"]
    assert [s.n for s in spans] == [0, 1, 2, 0]


def test_texts_include_raw_filler_between_span_tokens() -> None:
    (span,) = two("fix big large thing", "fix bag, uh, huge thing")
    assert span.texts["m1"] == "bag, uh, huge"
    assert span.norm["m1"] == ("bag", "huge")


def test_context_is_twelve_raw_words_and_crosses_segment_boundaries() -> None:
    first = " ".join(f"w{i}" for i in range(20))
    second = " ".join(f"v{i}" for i in range(20))
    base = hyp(first + " alpha", "beta " + second)
    other = hyp(first + " alpha", "gamma " + second)
    (span,) = spans_of({"base": base, "m1": other})
    assert span.segment == 1
    before, after = span.context["base"]
    assert before.split() == [f"w{i}" for i in range(9, 20)] + ["alpha"]
    assert len(before.split()) == CONTEXT_WORDS
    assert after.split() == [f"v{i}" for i in range(12)]
    assert span.context["m1"][0] == before


def test_context_crossing_forward_into_next_segment() -> None:
    base = hyp("one two beta", "next words follow here")
    other = hyp("one two gamma", "next words follow here")
    (span,) = spans_of({"base": base, "m1": other})
    assert span.context["base"] == ("one two", "next words follow here")


def test_context_for_gap_only_model_anchors_after_its_previous_token() -> None:
    hyps = {"base": hyp("a b c d"), "m1": hyp("a b X c d"), "m2": hyp("a b c d")}
    (span,) = spans_of(hyps)
    assert span.texts["m2"] == ""
    assert span.context["m2"] == ("a b", "c d")
    assert span.context["m1"] == ("a b", "c d")


def test_context_for_gap_only_model_at_segment_start() -> None:
    hyps = {"base": hyp("old", "a b"), "m1": hyp("old", "X a b")}
    (span,) = spans_of(hyps)
    assert span.context["base"] == ("old", "a b")
    assert span.context["m1"] == ("old", "a b")


def test_span_record_has_fixed_keys_and_values() -> None:
    (span,) = two("use postgres now", "use post grass now", ("postgres",))
    record = span_record(span)
    assert list(record) == [
        "id", "recording_id", "segment", "n", "columns", "start", "end",
        "class", "tags", "texts", "norm", "context",
    ]  # fmt: skip
    assert record["class"] == "material"
    assert record["tags"] == ["domain_term"]
    assert record["norm"] == {"base": "postgres", "m1": "post grass"}
    assert record["context"]["base"] == {"before": "use", "after": "now"}
    assert record["columns"] == [1, 2]
    json.dumps(record)


def test_write_spans_round_trip(tmp_path: Path) -> None:
    spans = two("use postgres now", "use post grass nöw")
    path = tmp_path / "spans.jsonl"
    assert write_spans(path, spans) == 1
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [span_record(s) for s in spans]
    assert "nöw" in lines[0]
    assert [p.name for p in tmp_path.iterdir()] == ["spans.jsonl"]


def test_write_spans_replaces_and_handles_empty(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    path.write_text("old\n", encoding="utf-8")
    assert write_spans(path, []) == 0
    assert path.read_text(encoding="utf-8") == ""


def test_write_spans_failure_leaves_old_file_and_no_temp(tmp_path: Path) -> None:
    path = tmp_path / "spans.jsonl"
    path.write_text("old\n", encoding="utf-8")

    def broken() -> Any:
        yield two("a b", "a c")[0]
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        write_spans(path, broken())
    assert path.read_text(encoding="utf-8") == "old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["spans.jsonl"]


def test_glossary_terms_are_normalized_unique_and_nonempty() -> None:
    terms = glossary_terms()
    assert terms
    assert len(terms) == len(set(terms))
    assert all(t and t == t.strip() for t in terms)


def test_glossary_terms_drop_terms_that_normalize_to_nothing_and_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("voiceintake.compare.spans.load_glossary", lambda: ("Postgres", "", "postgres", "OpenSpec"))
    assert glossary_terms() == ("postgres", "openspec")


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (("a", "cat"), ("a", "cat"), True),
        (("a", "the", "cat"), ("a", "cat"), True),
        (("a", "cat", "the"), ("a", "cat", "of"), True),
        (("a", "big", "cat"), ("a", "cat"), False),
        (("a", "the", "of"), ("a",), False),
        (("a", "x"), ("a", "y"), False),
    ],
)
def test_one_edit_function_words(a: tuple[str, ...], b: tuple[str, ...], expected: bool) -> None:
    assert _one_edit_function_words(a, b) is expected


def test_find_spans_is_deterministic() -> None:
    hyps = {
        "base": hyp("one a two b three", "x y z"),
        "m1": hyp("one c two d three", "x z"),
        "m2": hyp("one a two e three please", "x y z"),
    }
    segs: list[SegmentAlignment] = align_recording(REC, hyps, "base")
    assert find_spans(segs, ("two",)) == find_spans(segs, ("two",))
    assert [span_record(s) for s in spans_of(hyps)] == [span_record(s) for s in spans_of(hyps)]


@pytest.mark.parametrize(("spoken", "digits"), [("one hundred", "100"), ("one thousand", "1000")])
def test_a_number_written_out_against_digits_is_formatting(spoken: str, digits: str) -> None:
    """The normalizer turns `hundred` into `100` alone, so only `one` differs; the check takes the number (row 56)."""
    hyps = {
        "base": hyp(f"we have {spoken} notes"),
        "m1": hyp(f"we have {digits} notes"),
        "m2": hyp(f"we have {digits} notes"),
    }
    (span,) = spans_of(hyps)
    assert span.span_class == "formatting"
    assert span.tags == ()  # auto-resolved, not a suspected hallucination


def test_a_number_beside_a_real_difference_is_not_formatting() -> None:
    (span,) = two("we have one hundred new notes", "we have 100 old notes")
    assert span.span_class == "material"
