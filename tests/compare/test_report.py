# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare report` (tasks 8.1, 8.2): the decision rule, the bootstrap, the report sections, the refusals and the
text-free aggregate.

Runs are seeded on disk with `test_evaluate.Run` (sample.json, run.json) plus a synthetic `metrics.json`,
`spans.jsonl` and `verdicts.jsonl` whose figures the tests choose. The sentinel `zebracorn` sits in every text field
(span texts, norm, context, verdict `correct_text` and `answer`): it may reach `report.md` only in its appendix and
never `report-aggregate.md` or a message (ADR-0016).
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.compare import evaluate, report, review
from voiceintake.compare.errors import REVIEW_INCOMPLETE, SPANS_MISSING, VERDICTS_INVALID, CompareError
from voiceintake.compare.metrics import PATHOLOGY_KINDS

from .test_evaluate import BASE, CANDIDATES, SENTINEL, WHISPER, Run
from .test_review import LINE_CHAR_IDS, LINE_CHARS, write_real_spans

runner = CliRunner()
FP32 = CANDIDATES[0]
MODELS = [BASE, *CANDIDATES]
RUN_ID = "0190a1b2-0000-7000-8000-000000000001"
BASELINE_ROW = f"| {BASE} "


@dataclass
class G:
    """A graded span and its verdict."""

    rec: int
    correct: list[str]
    severity: str = "meaning"
    cls: str = "material"
    tags: list[str] = field(default_factory=list)
    contested: list[str] = field(default_factory=list)
    agent: list[str] | None = None
    status: str = "resolved"
    source: str = "user"
    text: str | None = None
    graded: bool = True  # False: no verdict line is written


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    made = Run(tmp_path)
    monkeypatch.setattr(report, "get_settings", lambda: made.settings)
    return made


def write_lines(path: Path, items: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(i) + "\n" for i in items), encoding="utf-8")


def span_record(run: Run, index: int, g: G | str, n: int) -> dict[str, Any]:
    cls = g if isinstance(g, str) else g.cls
    rec = run.ids[0 if isinstance(g, str) else g.rec]
    return {
        "id": f"{rec}:0:{n}",
        "recording_id": rec,
        "segment": 0,
        "n": n,
        "columns": [1, 2],
        "start": 0.5,
        "end": 1.5,
        "class": cls,
        "tags": [] if isinstance(g, str) else g.tags,
        "texts": {m: f"{SENTINEL} {m}" for m in MODELS},
        "norm": {m: [SENTINEL] for m in MODELS},
        "context": {m: [SENTINEL, SENTINEL] for m in MODELS},
        "contested_for": [] if isinstance(g, str) else g.contested,
    }


def seed(
    run: Run,
    graded: list[G],
    *,
    words: list[int] | None = None,
    formatting: int = 0,
    filler: int = 0,
    pathology: dict[str, int] | None = None,
    rtf: dict[str, float | None] | None = None,
    excluded: list[dict[str, Any]] | None = None,
    fingerprinted: bool = True,
) -> None:
    """Write metrics.json, spans.jsonl and verdicts.jsonl (each verdict with its span's `span_sha256` unless
    `fingerprinted` is False, a legacy file). Every model has `words[i]` words in recording i."""
    per_rec = words or [1000, 1000, 500]
    classes = [g for g in graded] + ["formatting"] * formatting + ["filler"] * filler
    spans = [span_record(run, i, g, i) for i, g in enumerate(classes)]
    write_lines(run.dir / evaluate.SPANS_FILE, spans)
    verdicts = [
        {
            "span_id": s["id"],
            "recording_id": s["recording_id"],
            "class": s["class"],
            "tags": s["tags"],
            "status": g.status,
            "correct_labels": [],
            "correct_models": g.correct,
            "correct_text": g.text if g.text is not None else (f"{SENTINEL} fixed" if not g.correct else None),
            "severity": g.severity,
            "source": g.source,
            "agent_grade": g.agent if g.agent is not None else g.correct,
            "agent_confidence": "high",
            "answer": f"none: {SENTINEL}",
            **({"span_sha256": review.span_fingerprint(s)} if fingerprinted else {}),
        }
        for s, g in zip(spans, graded, strict=False)
        if g.graded
    ]
    write_lines(run.dir / "verdicts.jsonl", verdicts)
    by_class = {c: sum(1 for s in spans if s["class"] == c) for c in ("formatting", "filler", "minor", "material")}
    path = pathology or {}
    speeds = rtf or {m: 1.0 for m in CANDIDATES}
    overall = {
        "words": dict.fromkeys(MODELS, sum(per_rec)),
        "pairwise_wer": {r: {h: 0.1 for h in MODELS if h != r} for r in MODELS},
        "unanimity": {"columns": 100, "unanimous": 90, "rate": 0.9},
        "loo_majority": {
            m: {"majority_columns": 50, "disagreements": 5, "per_100": 10.0, "contested_columns": 2} for m in MODELS
        },
        "quantization": {"wer_fp32_vs_int8": 0.01, "wer_int8_vs_fp32": 0.02, "spans_differing": 4},
        "spans": {
            "total": len(spans),
            "by_class": by_class,
            "by_tag": {"domain_term": 1, "hallucination_suspect": 0},
            "per_1000_baseline_words": dict.fromkeys(by_class, 1.5),
        },
        "pathology": {m: {**dict.fromkeys(PATHOLOGY_KINDS, 0), "total": path.get(m, 0)} for m in MODELS},
        "confidence": {
            WHISPER: {
                "segments": 6,
                "mean_avg_logprob": -0.2,
                "p10_avg_logprob": -0.5,
                "non_finite_avg_logprob": 0,
                "no_speech_over_0_6": 1,
            }
        },
    }
    doc = {
        "schema_version": 1,
        "run_id": run.run_id,
        "baseline_key": BASE,
        "models": MODELS,
        "families": {m: "family-" + m[:4] for m in MODELS},
        "recordings_included": run.ids,
        "recordings_excluded": excluded or [],
        "overall": overall,
        "per_recording": {rid: {"words": dict.fromkeys(MODELS, per_rec[i])} for i, rid in enumerate(run.ids)},
        "runtime": {m: {"rtf": speeds.get(m), "peak_rss_mb": 123.4, "truncated_cuts": 0} for m in CANDIDATES},
        "pathology_locations": [{"recording_id": run.ids[0], "segment": 0, "model": BASE, "kind": "empty"}],
        "char_run_distribution": {m: {"3": 1} for m in MODELS},
    }
    (run.dir / evaluate.METRICS_FILE).write_text(json.dumps(doc), encoding="utf-8")


def candidate_win(run: Run) -> None:
    """The baseline has 25 meaning errors in 2,500 words (10.0 per 1,000); FP32 has 24 (9.6)."""
    graded = [
        G(i % 3, [], tags=["domain_term"] if i < 4 else [], contested=[WHISPER] if i < 6 else []) for i in range(24)
    ]
    graded.append(G(0, [FP32], tags=["domain_term"], contested=[FP32]))
    seed(run, graded)


def read(run: Run, name: str = "report.md") -> str:
    return (run.dir / name).read_text(encoding="utf-8")


def cli(run: Run, *extra: str) -> Any:
    return runner.invoke(app, ["compare", "report", run.run_id, *extra])


def outputs(run: Run) -> list[str]:
    return sorted(p.name for p in run.dir.glob("report*.md"))


# ----------------------------------------------------------------------------------------------------------------
# The decision rule


def ranks(
    meaning: dict[str, float | None],
    minor: dict[str, float | None] | None = None,
    pathology: dict[str, int] | None = None,
    rtf: dict[str, float | None] | None = None,
    models: list[str] | None = None,
) -> list[str]:
    names = models or list(meaning)
    return report.rank_models(
        names,
        names[0],
        meaning,
        minor or dict.fromkeys(names, 1.0),
        pathology or dict.fromkeys(names, 0),
        rtf or {},
    )


def test_candidate_with_fewer_meaning_errors_ranks_first() -> None:
    assert ranks({"base": 10.0, "cand": 9.6})[0] == "cand"


def test_baseline_ranks_first_when_no_candidate_has_fewer_meaning_errors() -> None:
    assert ranks({"base": 9.0, "a": 9.6, "b": 12.0})[0] == "base"


def test_tie_on_meaning_is_broken_by_fewer_minor_errors() -> None:
    order = ranks({"base": 12.0, "a": 8.2, "b": 8.2}, minor={"base": 30.0, "a": 20.1, "b": 18.4})
    assert order[0] == "b"


def test_meaning_rates_equal_at_one_decimal_tie() -> None:
    order = ranks({"base": 12.0, "a": 8.21, "b": 8.24}, minor={"base": 30.0, "a": 20.1, "b": 18.4})
    assert order[0] == "b"


def test_tie_on_meaning_and_minor_is_broken_by_fewer_pathology_flags() -> None:
    order = ranks({"base": 12.0, "a": 8.2, "b": 8.2}, pathology={"base": 5, "a": 3, "b": 1})
    assert order[0] == "b"


def test_tie_involving_the_baseline_keeps_the_baseline() -> None:
    order = ranks({"base": 8.2, "a": 8.2}, rtf={"a": 0.1})
    assert order[0] == "base"


def test_tie_between_candidates_is_broken_by_the_lower_real_time_factor() -> None:
    order = ranks({"base": 12.0, "a": 8.2, "b": 8.2}, rtf={"a": 2.1, "b": 0.9})
    assert order[0] == "b"


def test_a_model_without_a_real_time_factor_ranks_after_one_with() -> None:
    order = ranks({"base": 12.0, "a": 8.2, "b": 8.2}, rtf={"a": None, "b": 5.0})
    assert order[0] == "b"


def test_a_model_without_words_ranks_last() -> None:
    assert ranks({"base": 12.0, "a": None})[0] == "base"


def test_rounding_to_one_decimal_is_half_up() -> None:
    assert report.round_half_up(8.25) == Decimal("8.3")  # round() would give 8.2
    assert report.round_half_up(8.35) == Decimal("8.4")
    assert report.round_half_up(9.6000000000000001) == Decimal("9.6")


# ----------------------------------------------------------------------------------------------------------------
# The bootstrap


def test_bootstrap_intervals_are_the_same_for_the_same_run_id() -> None:
    words = {"base": [100, 200, 150, 120], "cand": [100, 200, 150, 120]}
    errors = {"base": [3, 1, 0, 2], "cand": [1, 1, 0, 0]}
    first = report.bootstrap_intervals(RUN_ID, words, errors, "base")
    assert first == report.bootstrap_intervals(RUN_ID, words, errors, "base")
    assert first[0]["base"] is not None and first[1]["cand"] is not None


def test_another_run_id_draws_other_resamples() -> None:
    words = {"base": [90 + 13 * i for i in range(12)], "cand": [100 + 7 * i for i in range(12)]}
    errors = {"base": [(i * 7) % 5 for i in range(12)], "cand": [(i * 3) % 4 for i in range(12)]}
    other = report.bootstrap_intervals(RUN_ID[:-1] + "2", words, errors, "base")
    assert other != report.bootstrap_intervals(RUN_ID, words, errors, "base")


def test_a_difference_that_every_recording_shares_has_an_interval_below_zero() -> None:
    words = {"base": [100, 100, 100], "cand": [100, 100, 100]}
    errors = {"base": [5, 5, 5], "cand": [0, 0, 0]}
    low, high = report.bootstrap_intervals(RUN_ID, words, errors, "base")[1]["cand"] or (0.0, 0.0)
    assert high < 0 and low < 0


def test_a_resample_with_no_words_has_no_rate_and_no_interval() -> None:
    words = {"base": [0, 0], "cand": [0, 0]}
    errors = {"base": [0, 0], "cand": [0, 0]}
    rates, diffs = report.bootstrap_intervals(RUN_ID, words, errors, "base")
    assert rates == {"base": None, "cand": None} and diffs == {"cand": None}


# ----------------------------------------------------------------------------------------------------------------
# The report


def test_report_after_adjudication_lists_rates_the_recommendation_and_the_difference(run: Run) -> None:
    candidate_win(run)
    result = cli(run)
    assert result.exit_code == 0, result.output
    text = read(run)
    assert f"**Outcome: recommend {FP32}**" in text
    assert "-0.4" in text  # 9.6 against 10.0
    assert "| 10.0 |" in text and "| 9.6 |" in text
    assert "95 % interval" in text and "Rule:" in text
    assert "(10,000 resamples" in text
    assert "recommend " + FP32 in result.output and str(run.dir / "report.md") in result.output
    assert outputs(run) == ["report.md"]


def test_baseline_with_the_fewest_meaning_errors_is_kept(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [BASE]), G(2, [BASE, FP32])])
    result = cli(run)
    assert result.exit_code == 0
    assert "**Outcome: keep the production model**" in read(run)
    assert "keep the production model" in result.output


def test_a_win_whose_interval_includes_zero_is_flagged_within_noise(run: Run) -> None:
    candidate_win(run)  # the one span FP32 got right sits in one recording: some resamples miss it
    cli(run)
    assert "the difference is within noise" in read(run)


def test_a_win_whose_interval_excludes_zero_is_not_flagged(run: Run) -> None:
    seed(run, [G(i % 3, [FP32]) for i in range(30)])
    cli(run)
    assert "The interval of the difference includes zero" not in read(run)


def test_errors_per_1000_words_split_meaning_and_minor_and_count_resolved_spans_only(run: Run) -> None:
    seed(
        run,
        [
            G(0, [FP32]),  # the baseline errs (meaning)
            G(1, [BASE], severity="minor", cls="minor"),  # FP32 errs (minor)
            G(2, [BASE], status="unresolved"),  # counts toward nobody
        ],
    )
    cli(run)
    text = read(run)
    assert f"| {BASE} | 2500 | 1 | 0.40 | 0 | 0.00 |" in text
    assert f"| {FP32} | 2500 | 0 | 0.00 | 1 | 0.40 |" in text
    assert "Unresolved spans (1) count toward no model" in text


def test_contested_win_rate_uses_resolved_contested_spans_for_every_model(run: Run) -> None:
    seed(
        run,
        [
            G(0, [FP32], contested=[WHISPER]),
            G(1, [FP32, BASE], contested=[WHISPER]),
            G(2, [BASE], contested=[]),  # not contested
            G(2, [BASE], contested=[WHISPER], status="unresolved"),  # not resolved
        ],
    )
    cli(run)
    text = read(run)
    assert "Spans counted: 2." in text
    assert f"| {FP32} | 2 | 2 | 1.000 |" in text and f"| {BASE} | 1 | 2 | 0.500 |" in text


def test_domain_term_accuracy_counts_resolved_domain_term_spans(run: Run) -> None:
    seed(run, [G(0, [FP32], tags=["domain_term"]), G(1, [BASE], tags=["domain_term"]), G(2, [BASE])])
    cli(run)
    text = read(run)
    assert "## Domain-term accuracy" in text
    section = text.split("## Domain-term accuracy")[1].split("## ")[0]
    assert "Spans counted: 2." in section and f"| {BASE} | 1 | 2 | 0.500 |" in section


def test_counts_show_auto_resolved_overridden_unresolved_and_agreement(run: Run) -> None:
    seed(
        run,
        [
            G(0, [FP32], agent=[FP32]),
            G(1, [FP32], agent=[BASE]),  # overridden
            G(2, [BASE], agent=[BASE], source="agent_default"),
            G(2, [BASE], status="unresolved"),
        ],
        formatting=3,
        filler=2,
    )
    cli(run)
    text = read(run)
    assert "| Auto-resolved (formatting and filler) | 5 |" in text
    assert "| Agent defaults (blank answers) | 1 |" in text
    assert "(answered; correct models differ from the agent's grade) | 1 |" in text
    assert "| Unresolved | 1 |" in text
    assert "Agent-user agreement rate (verdicts the user answered): 0.500 (1 of 2)." in text  # the default is no answer


def test_quantization_section_compares_int8_and_fp32(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [BASE]), G(2, [FP32])])
    cli(run)
    text = read(run)
    assert "## Quantization" in text
    assert "| WER, fp32 against int8 as reference | 0.010 |" in text
    assert "| Spans where their normalized texts differ (metrics) | 4 |" in text
    assert "| Resolved graded spans where only int8 is correct | 2 |" in text
    assert "| Resolved graded spans where only fp32 is correct | 1 |" in text
    assert "fp32 minus int8 | +0.40 |" in text or "fp32 minus int8 | -0.40 |" in text


def test_quantization_section_is_absent_without_both_models(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    run.manifest["models"] = [m for m in run.manifest["models"] if m["key"] != FP32]
    run.manifest["pairs"].pop(FP32)
    run.save()
    doc = json.loads((run.dir / evaluate.METRICS_FILE).read_text(encoding="utf-8"))
    models = [m for m in MODELS if m != FP32]
    doc["models"] = models
    overall = doc["overall"]
    overall.pop("quantization")
    for block in ("words", "loo_majority", "pathology"):
        overall[block].pop(FP32)
    overall["pairwise_wer"] = {r: {h: 0.1 for h in models if h != r} for r in models}
    for rid in run.ids:
        doc["per_recording"][rid]["words"].pop(FP32)
    doc["families"].pop(FP32)
    doc["runtime"].pop(FP32)
    (run.dir / evaluate.METRICS_FILE).write_text(json.dumps(doc), encoding="utf-8")
    assert cli(run).exit_code == 0
    assert "## Quantization" not in read(run)


def test_every_metric_of_metrics_json_is_a_table(run: Run) -> None:
    seed(run, [G(0, [BASE])], pathology={WHISPER: 2}, rtf={m: 0.5 for m in CANDIDATES})
    cli(run)
    text = read(run)
    for heading in (
        "### Words",
        "### Pairwise WER",
        "### Unanimity",
        "### Leave-one-out majority",
        "### Spans (total 1)",
        "### Pathology flags",
        "### Confidence",
        "### Runtime",
        "Per 1,000 baseline words",
        "hallucination_suspect",
    ):
        assert heading in text
    assert f"| {WHISPER} | 2 | 0 | 0 | 0 | 2 |" not in text  # kinds are columns; the total is last
    assert "| Model | empty | ngram_loop | char_run | length_outlier | Total |" in text
    assert "Peak memory is the run process's high-water mark" in text
    assert f"| {WHISPER} | 0 | 0 | 0 | 0 | 2 |" in text
    assert f"| {WHISPER} | 0.500 | 123.4 | 0 |" in text
    assert "pathology_locations" not in text and "char_run" in text.split("### Pathology flags")[1]


def test_the_header_lists_models_families_and_excluded_recordings(run: Run) -> None:
    seed(run, [G(0, [BASE])], excluded=[{"recording_id": "other-rec", "reason": "pairs_not_done", "models": [WHISPER]}])
    cli(run)
    text = read(run)
    assert f"# Transcription model comparison {run.run_id}" in text
    assert "family-whis" in text and "Recordings excluded: 1." in text
    assert "| other-rec | pairs_not_done | whisper-large-v3 |" in text


# ----------------------------------------------------------------------------------------------------------------
# Tag agreement


def figures(rate: float | None, recordings: int = 4) -> dict[str, Any]:
    return {
        "recordings": recordings,
        "agreement_rate": rate,
        "differs_from_baseline": None,
        "mean_target_confidence": 0.8,
    }


def seed_tags(
    run: Run, *, floor: float | None = 0.1, schema: int = 2, edit: Callable[[dict[str, Any]], None] | None = None
) -> None:
    tags = run.dir / "tags.jsonl"
    tags.write_bytes(b'{"model": "x"}\n')
    rates = {BASE: 0.8, FP32: 0.85, WHISPER: 0.5}
    doc: dict[str, Any] = {
        "schema_version": schema,
        "run_id": run.run_id,
        "repeats": 2,
        "models_summary": {
            m: {"figures": figures(r), "by_method": {"single": figures(r, 3), "bulk": figures(None, 1)}}
            for m, r in rates.items()
        },
        "noise_floor": {
            "repeats": 2 if floor is not None else 1,
            "baseline_repeat_disagreement": floor,
            "baseline_recordings_compared": 4,
            "baseline_vs_stored_disagreement": 0.2,
            "baseline_repeats_compared": 8,
        },
    }
    if schema == 2:
        doc["tags_sha256"] = hashlib.sha256(tags.read_bytes()).hexdigest()
    if edit:
        edit(doc)
    (run.dir / "tags-summary.json").write_text(json.dumps(doc), encoding="utf-8")


def tag_section(run: Run) -> str:
    return read(run).split("## Tag agreement")[1].split("## Pipeline signals")[0]


def test_tag_section_shows_figures_the_noise_column_the_floor_and_both_caveats(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run)
    cli(run)
    section = tag_section(run)
    assert f"| {FP32} | 4 | 0.850 | 0.850 (n=3) | n/a (n=1) | - | 0.800 | within the tagger's noise |" in section
    assert f"| {WHISPER} | 4 | 0.500 |" in section and section.count("within the tagger's noise") == 1
    assert "baseline repeat disagreement 0.100" in section and "stored suggestion 0.200" in section
    assert "anchoring" in section and "information only" in section


def test_a_difference_equal_to_the_noise_floor_is_not_within_noise(run: Run) -> None:
    seed(run, [G(0, [BASE])])

    def exact(doc: dict[str, Any]) -> None:  # 0.875 - 0.75 is exactly the floor 0.125
        doc["models_summary"][BASE]["figures"]["agreement_rate"] = 0.75
        doc["models_summary"][FP32]["figures"]["agreement_rate"] = 0.875
        doc["noise_floor"]["baseline_repeat_disagreement"] = 0.125

    seed_tags(run, edit=exact)
    cli(run)
    assert "within the tagger's noise" not in tag_section(run)


def test_a_difference_equal_to_the_floor_after_float_subtraction_is_not_within_noise(run: Run) -> None:
    seed(run, [G(0, [BASE])])

    def inexact(doc: dict[str, Any]) -> None:  # 0.95 - 0.85 is 0.0999... as floats; the floor is 0.1
        doc["models_summary"][BASE]["figures"]["agreement_rate"] = 0.85
        doc["models_summary"][FP32]["figures"]["agreement_rate"] = 0.95
        doc["noise_floor"]["baseline_repeat_disagreement"] = 0.1

    seed_tags(run, edit=inexact)
    cli(run)
    assert "within the tagger's noise" not in tag_section(run)


def test_one_repeat_says_there_is_no_noise_floor(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run, floor=None)
    cli(run)
    section = tag_section(run)
    assert "none (one repeat: no noise floor)" in section and "within the tagger's noise" not in section


def test_a_schema_1_tag_summary_is_shown_with_a_note(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run, schema=1)
    cli(run)
    section = tag_section(run)
    assert "could not be checked against tags.jsonl" in section and "| 0.850 |" in section


def test_a_missing_tag_summary_gives_a_note_naming_the_command(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    result = cli(run)
    assert result.exit_code == 0
    assert f"tags-summary.json is missing; run `vi compare tag {run.run_id}`" in tag_section(run)


def tag_note_cases() -> list[tuple[str, Callable[[Run], Any], str]]:
    def stale(run: Run) -> None:
        (run.dir / "tags.jsonl").write_bytes(b"changed\n")

    def no_tags(run: Run) -> None:
        (run.dir / "tags.jsonl").unlink()

    def garbled(run: Run) -> None:
        (run.dir / "tags-summary.json").write_text("{not json", encoding="utf-8")

    def not_an_object(run: Run) -> None:
        (run.dir / "tags-summary.json").write_text("[]", encoding="utf-8")

    def other_run(run: Run) -> None:
        change(run, lambda d: d.update(run_id="another"))

    def unknown_schema(run: Run) -> None:
        change(run, lambda d: d.update(schema_version=3))

    def bool_schema(run: Run) -> None:
        change(run, lambda d: d.update(schema_version=True))

    def bool_figure(run: Run) -> None:
        change(run, lambda d: d["models_summary"][BASE]["figures"].update(agreement_rate=True))

    def nan_figure(run: Run) -> None:
        change(run, lambda d: d["models_summary"][BASE]["figures"].update(agreement_rate=float("nan")))

    def missing_figure(run: Run) -> None:
        change(run, lambda d: d["models_summary"][BASE]["by_method"].pop("bulk"))

    def bad_floor(run: Run) -> None:
        change(run, lambda d: d["noise_floor"].update(baseline_repeat_disagreement="x"))

    def change(run: Run, edit: Callable[[dict[str, Any]], None]) -> None:
        doc = json.loads((run.dir / "tags-summary.json").read_text(encoding="utf-8"))
        edit(doc)
        (run.dir / "tags-summary.json").write_text(json.dumps(doc), encoding="utf-8")

    does_not_belong = "does not belong to tags.jsonl; run `vi compare tag"
    return [
        ("stale hash", stale, does_not_belong),
        ("tags.jsonl missing", no_tags, does_not_belong),
        ("unreadable", garbled, "cannot be read"),
        ("not an object", not_an_object, "is missing or not an object"),
        ("another run", other_run, "is for another run"),
        ("unknown schema", unknown_schema, "schema_version this report does not read"),
        ("bool schema", bool_schema, "schema_version this report does not read"),
        ("bool figure", bool_figure, "agreement_rate is missing or not a finite number"),
        ("nan figure", nan_figure, "agreement_rate is missing or not a finite number"),
        ("missing figure", missing_figure, "by_method.bulk is missing"),
        ("bad floor", bad_floor, "baseline_repeat_disagreement"),
    ]


@pytest.mark.parametrize(
    ("name", "damage", "expected"), tag_note_cases(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_a_tag_summary_problem_gives_a_note_and_the_report_is_still_written(
    run: Run, name: str, damage: Callable[[Run], Any], expected: str
) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run)
    damage(run)
    result = cli(run)
    assert result.exit_code == 0, name
    section = tag_section(run)
    assert expected in section and "Not shown:" in section and "vi compare tag" in section
    assert "| 0.850 |" not in section
    assert (run.dir / "report.md").exists()


# ----------------------------------------------------------------------------------------------------------------
# Pipeline signals


def bucket_block(count: int = 2) -> dict[str, Any]:
    return {b: {"count": count, "share": 0.25} for b in ("high", "low", "new")}


def group(name: str, version: str | None, **review: Any) -> dict[str, Any]:
    cells = {"reviews": 4, "overrides": 1, "override_rate": 0.25}
    return {
        "model_name": name,
        "model_version": version,
        "transcription": {
            "transcripts": 9,
            "failed": 1,
            "failure_rate": 0.111,
            "rtf_rows": 8,
            "rtf_median": 0.31,
            "rtf_p90": 0.55,
        },
        "tagging": {
            "suggestions": 7,
            "buckets": bucket_block(),
            "mean_confidence": None,
            "repaired": 1,
            "repaired_share": 0.14,
        },
        "review": {
            "reviews": 4,
            "discards": 1,
            "discard_rate": 0.25,
            "override_rate": 0.5,
            "transcript_issue_rate": None,
            "by_bucket": {b: dict(cells) for b in ("high", "low", "new")},
            "by_method": {m: dict(cells) for m in ("single", "bulk")},
            **review,
        },
    }


def seed_signals(run: Run, edit: Callable[[dict[str, Any]], None] | None = None) -> None:
    doc: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run.run_id,
        "created_at": "2026-12-01T00:00:00+00:00",
        "transcripts_without_model_name": 3,
        "groups": [group("nvidia/parakeet|v3", None), group("other-model", "v9|x")],
    }
    if edit:
        edit(doc)
    (run.dir / "signals.json").write_text(json.dumps(doc), encoding="utf-8")


def signals_section(run: Run) -> str:
    return read(run).split("## Pipeline signals per transcript model")[1].split("## Caveats")[0]


def test_every_signals_group_is_shown_with_null_rates_as_n_a_and_pipes_escaped(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_signals(run)
    cli(run)
    section = signals_section(run)
    assert (
        "| nvidia/parakeet\\|v3 | n/a | 9 | 0.111 | 0.310 | 0.550 | 7 | 0.250 / 0.250 / 0.250 | n/a | 0.140 |"
        in section
    )
    assert "other-model | v9\\|x |" in section
    assert "0.250 (n=4)" in section  # override rate by bucket and by method
    assert "Transcripts without a model name (in no group): 3." in section


def test_signals_without_unnamed_transcripts_omit_that_line(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_signals(run, lambda d: d.update(transcripts_without_model_name=0))
    cli(run)
    assert "without a model name" not in signals_section(run)


def signals_cases() -> list[tuple[str, Callable[[dict[str, Any]], None] | None, str]]:
    return [
        ("missing", None, "signals.json is missing; run `vi compare signals"),
        ("another run", lambda d: d.update(run_id="another"), "is for another run"),
        ("unknown schema", lambda d: d.update(schema_version=2), "schema_version this report does not read"),
        ("bool schema", lambda d: d.update(schema_version=True), "schema_version this report does not read"),
        ("no groups", lambda d: d.pop("groups"), "groups is missing or not a list"),
        ("nan rate", lambda d: d["groups"][0]["transcription"].update(failure_rate=float("inf")), "failure_rate"),
        ("bool count", lambda d: d["groups"][1]["tagging"].update(suggestions=True), "suggestions is missing"),
        ("missing bucket", lambda d: d["groups"][0]["review"]["by_bucket"].pop("low"), "by_bucket.low is missing"),
        ("bad name", lambda d: d["groups"][0].update(model_name=5), "model_name"),
        ("bad version", lambda d: d["groups"][0].update(model_version=5), "model_version"),
        ("bad count", lambda d: d.update(transcripts_without_model_name=-1), "transcripts_without_model_name"),
    ]


@pytest.mark.parametrize(("name", "edit", "expected"), signals_cases(), ids=lambda v: v if isinstance(v, str) else "")
def test_a_signals_problem_gives_a_note_and_the_report_is_still_written(
    run: Run, name: str, edit: Callable[[dict[str, Any]], None] | None, expected: str
) -> None:
    seed(run, [G(0, [BASE])])
    if edit is not None:
        seed_signals(run, edit)
    assert cli(run).exit_code == 0, name
    section = signals_section(run)
    assert expected in section and "Not shown:" in section and "vi compare signals" in section


def test_an_unreadable_signals_file_gives_a_note(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    (run.dir / "signals.json").write_text("{", encoding="utf-8")
    assert cli(run).exit_code == 0
    assert "cannot be read" in signals_section(run)


# ----------------------------------------------------------------------------------------------------------------
# Caveats


def test_caveats_sum_the_vad_counts_and_count_recordings_without_one(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    run.manifest["recordings"] = [
        {"recording_id": run.ids[0], "vad": {"dropped_chunks": 4, "unmatched_segments": 1, "error": None}},
        {"recording_id": run.ids[1], "vad": {"dropped_chunks": 3, "unmatched_segments": 0, "error": None}},
        "malformed",
        {"recording_id": run.ids[2], "vad": {"dropped_chunks": None, "unmatched_segments": None, "error": "x"}},
    ]
    run.save()
    cli(run)
    text = read(run).split("## Caveats")[1]
    assert "7 VAD chunks the baseline dropped as empty, 1 baseline segments with no VAD chunk; 1 recordings" in text
    assert "blind spot" in text and "decoded alone" in text and "gate M2" in text and "`small.en`" in text


@pytest.mark.parametrize("recordings", [None, "x", [{"recording_id": 1}], [{"recording_id": "r", "vad": "x"}]])
def test_a_malformed_vad_record_counts_as_no_count_not_a_refusal(run: Run, recordings: Any) -> None:
    seed(run, [G(0, [BASE])])
    run.manifest["recordings"] = recordings
    run.save()
    assert cli(run).exit_code == 0
    assert "0 VAD chunks the baseline dropped as empty, 0 baseline segments with no VAD chunk; 3 recordings" in read(
        run
    )


# ----------------------------------------------------------------------------------------------------------------
# The appendix and the aggregate


def test_the_appendix_lists_the_resolved_meaning_spans_where_the_pair_differs(run: Run) -> None:
    seed(
        run,
        [
            G(0, [FP32]),  # differs
            G(1, [FP32, BASE]),  # same
            G(2, [FP32], severity="minor", cls="minor"),  # not meaning
            G(1, [FP32], status="unresolved"),  # not resolved
            G(2, [], text=f"{SENTINEL} truth"),  # neither correct: same
            G(0, [BASE], text=None),  # differs, the other way
        ],
    )
    cli(run)
    appendix = read(run).split("## Appendix: spans that decided it")[1]
    assert f"### {run.ids[0]}:0:0" in appendix and f"### {run.ids[0]}:0:5" in appendix
    assert appendix.count("### ") == 2
    assert f"[correct] {FP32}: {SENTINEL} {FP32}" in appendix
    assert f"         {BASE}: {SENTINEL} {BASE}" in appendix
    assert f"correct: as {FP32}" in appendix and f"Recording {run.ids[0]}, segment 0, 0.50 to 1.50 s." in appendix


def test_with_the_baseline_recommended_the_appendix_compares_the_best_candidate(run: Run) -> None:
    # the baseline and WHISPER tie on one error each, so the baseline stays; every other candidate has four
    seed(run, [G(0, [BASE, WHISPER]), G(1, [BASE, WHISPER]), G(2, [BASE]), G(2, [WHISPER])])
    cli(run)
    text = read(run)
    assert "**Outcome: keep the production model**" in text
    appendix = text.split("## Appendix: spans that decided it")[1]
    assert f"where {WHISPER} and the baseline {BASE} differ" in appendix
    assert f"### {run.ids[2]}:0:2" in appendix and f"### {run.ids[2]}:0:3" in appendix and appendix.count("### ") == 2


def test_the_correct_text_is_fenced_with_a_fence_the_text_cannot_close(run: Run) -> None:
    seed(run, [G(0, [FP32], text="line one\nline ```` two | x")])
    cli(run)
    appendix = read(run).split("## Appendix")[1]
    assert "correct text: line one\nline ```` two | x" in appendix
    assert "\n`````\n" in appendix  # a fence of five backticks, longer than the text's run of four


def test_the_aggregate_has_no_appendix_and_no_text_and_writes_only_itself(run: Run) -> None:
    candidate_win(run)
    seed_tags(run)
    seed_signals(run)
    result = cli(run, "--aggregate-only")
    assert result.exit_code == 0, result.output
    assert outputs(run) == ["report-aggregate.md"]
    text = read(run, "report-aggregate.md")
    assert SENTINEL not in text and "Appendix" not in text and "## Recommendation" in text
    assert str(run.dir / "report-aggregate.md") in result.output and SENTINEL not in result.output


def test_the_full_report_holds_text_only_in_its_appendix(run: Run) -> None:
    candidate_win(run)
    cli(run)
    text = read(run)
    before, _, appendix = text.partition("## Appendix: spans that decided it")
    assert SENTINEL not in before and SENTINEL in appendix
    assert outputs(run) == ["report.md"]


def test_a_second_run_of_the_command_gives_the_same_report(run: Run) -> None:
    candidate_win(run)
    cli(run)
    first = read(run)
    cli(run)
    assert read(run) == first


# ----------------------------------------------------------------------------------------------------------------
# Refusals: the core inputs


def edit_json(run: Run, name: str, edit: Callable[[dict[str, Any]], None]) -> None:
    path = run.dir / name
    doc = json.loads(path.read_text(encoding="utf-8"))
    edit(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def edit_lines(run: Run, name: str, edit: Callable[[list[dict[str, Any]]], Any]) -> None:
    path = run.dir / name
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    edit(items)
    write_lines(path, items)


def metrics_damage() -> list[tuple[str, Callable[[Run], Any]]]:
    def raw(name: str, content: str) -> Callable[[Run], Any]:
        return lambda r: (r.dir / name).write_text(content, encoding="utf-8")

    def metrics(edit: Callable[[dict[str, Any]], None]) -> Callable[[Run], Any]:
        return lambda r: edit_json(r, evaluate.METRICS_FILE, edit)

    def spans(edit: Callable[[list[dict[str, Any]]], Any]) -> Callable[[Run], Any]:
        return lambda r: edit_lines(r, evaluate.SPANS_FILE, edit)

    return [
        ("metrics missing", lambda r: (r.dir / evaluate.METRICS_FILE).unlink()),
        ("metrics unreadable", raw(evaluate.METRICS_FILE, "{")),
        ("metrics not an object", raw(evaluate.METRICS_FILE, "[]")),
        ("metrics another run", metrics(lambda d: d.update(run_id="another"))),
        ("metrics other models", metrics(lambda d: d.update(models=d["models"][:-1]))),
        ("metrics other baseline", metrics(lambda d: d.update(baseline_key=FP32))),
        ("metrics no recordings", metrics(lambda d: d.update(recordings_included=[]))),
        ("metrics unknown recording", metrics(lambda d: d.update(recordings_included=["nope"]))),
        ("metrics bool words", metrics(lambda d: d["overall"]["words"].update({BASE: True}))),
        ("metrics null words", metrics(lambda d: d["overall"]["words"].update({BASE: None}))),
        ("metrics nan rate", metrics(lambda d: d["overall"]["unanimity"].update(rate=float("nan")))),
        (
            "metrics infinite pairwise",
            metrics(lambda d: d["overall"]["pairwise_wer"][BASE].update({FP32: float("inf")})),
        ),
        ("metrics string count", metrics(lambda d: d["overall"]["spans"]["by_class"].update(minor="1"))),
        ("metrics no runtime", metrics(lambda d: d.pop("runtime"))),
        ("metrics bad rtf", metrics(lambda d: d["runtime"][FP32].update(rtf="x"))),
        ("metrics bad excluded", metrics(lambda d: d.update(recordings_excluded=[{"recording_id": 1}]))),
        ("metrics no per-recording", metrics(lambda d: d["per_recording"].pop(d["recordings_included"][0]))),
        ("metrics quantization missing", metrics(lambda d: d["overall"].pop("quantization"))),
        ("metrics bad confidence", metrics(lambda d: d["overall"]["confidence"][WHISPER].update(segments=None))),
        ("spans missing", lambda r: (r.dir / evaluate.SPANS_FILE).unlink()),
        ("spans line not json", raw(evaluate.SPANS_FILE, "{\n")),
        ("spans line not object", raw(evaluate.SPANS_FILE, "[]\n")),
        ("spans field missing", spans(lambda s: s[0].pop("texts"))),
        ("spans bad class", spans(lambda s: s[0].update({"class": "weird"}))),
        ("spans bool segment", spans(lambda s: s[0].update(segment=True))),
        ("spans bad bound", spans(lambda s: s[0].update(start=float("nan")))),
        ("spans bad text", spans(lambda s: s[0]["texts"].update({BASE: 5}))),
        ("spans bad contested", spans(lambda s: s[0].update(contested_for=["nobody"]))),
        ("spans duplicate id", spans(lambda s: s[1].update(id=s[0]["id"]))),
        ("spans unknown recording", spans(lambda s: s[0].update(recording_id="nope"))),
        ("spans counts differ", spans(lambda s: s.pop())),
    ]


@pytest.mark.parametrize(("name", "damage"), metrics_damage(), ids=[n for n, _ in metrics_damage()])
def test_a_damaged_metrics_or_spans_file_is_refused_and_nothing_is_written(
    run: Run, name: str, damage: Callable[[Run], Any]
) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [])])
    damage(run)
    result = cli(run)
    assert result.exit_code == 2, name
    assert SPANS_MISSING in result.output and f"vi compare metrics {run.run_id}" in result.output
    assert ("metrics.json" in result.output) or ("spans.jsonl" in result.output)
    assert SENTINEL not in result.output
    assert outputs(run) == []
    assert cli(run, "--aggregate-only").exit_code == 2 and outputs(run) == []


def verdict_damage() -> list[tuple[str, Callable[[Run], Any]]]:
    def verdicts(edit: Callable[[list[dict[str, Any]]], Any]) -> Callable[[Run], Any]:
        return lambda r: edit_lines(r, "verdicts.jsonl", edit)

    def raw(content: str) -> Callable[[Run], Any]:
        return lambda r: (r.dir / "verdicts.jsonl").write_text(content, encoding="utf-8")

    return [
        ("verdict not json", raw("{\n")),
        ("verdict not an object", raw("[]\n")),
        ("verdict for an unknown span", verdicts(lambda v: v[0].update(span_id="nope:0:0"))),
        ("verdict for a formatting span", verdicts(lambda v: v[0].update(span_id="format:0:0"))),
        ("verdict for another recording", verdicts(lambda v: v[0].update(recording_id="nope"))),
        ("verdict of another class", verdicts(lambda v: v[0].update({"class": "minor"}))),
        ("duplicate verdict", verdicts(lambda v: v[1].update(span_id=v[0]["span_id"]))),
        ("verdict with an unknown model", verdicts(lambda v: v[0].update(correct_models=["nobody"]))),
        ("verdict with an unknown agent model", verdicts(lambda v: v[0].update(agent_grade=["nobody"]))),
        ("verdict with an unknown status", verdicts(lambda v: v[0].update(status="maybe"))),
        ("verdict with an unknown severity", verdicts(lambda v: v[0].update(severity="huge"))),
        ("verdict with an unknown source", verdicts(lambda v: v[0].update(source="robot"))),
        ("verdict with a bad correct text", verdicts(lambda v: v[0].update(correct_text=5))),
        ("verdict models not a list", verdicts(lambda v: v[0].update(correct_models="x"))),
    ]


@pytest.mark.parametrize(("name", "damage"), verdict_damage(), ids=[n for n, _ in verdict_damage()])
def test_a_verdict_that_disagrees_with_the_spans_is_refused_and_nothing_is_written(
    run: Run, name: str, damage: Callable[[Run], Any]
) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [])], formatting=1)
    damage(run)
    result = cli(run)
    assert result.exit_code == 2, name
    assert VERDICTS_INVALID in result.output and f"vi compare apply-review {run.run_id}" in result.output
    assert "verdicts.jsonl" in result.output and SENTINEL not in result.output
    assert outputs(run) == []


def test_a_verdict_for_an_unknown_span_is_refused(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: v[0].update(span_id="x:0:0"))
    with pytest.raises(CompareError) as caught:
        report.execute_report(run.settings, run.run_id)
    assert caught.value.code == VERDICTS_INVALID and caught.value.exit_code == 2
    assert SENTINEL not in str(caught.value)


def test_an_unreadable_verdicts_file_is_refused(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    (run.dir / "verdicts.jsonl").write_bytes(b"\xff\xfe\n")
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and "cannot be read" in result.output


def test_graded_spans_without_a_verdict_are_refused_listing_the_recordings(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [BASE], graded=False), G(2, [BASE], graded=False), G(2, [FP32])])
    result = cli(run)
    assert result.exit_code == 2
    assert REVIEW_INCOMPLETE in result.output and "2 graded spans have no verdict, in 2 recordings" in result.output
    assert (
        run.ids[1] in result.output
        and run.ids[2] in result.output
        and run.ids[0] not in result.output.split("recordings:")[1]
    )
    assert "vi compare apply-review" in result.output and outputs(run) == []


def test_an_unresolved_verdict_counts_as_a_verdict(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [], status="unresolved")])
    assert cli(run).exit_code == 0


def test_a_missing_verdicts_file_with_graded_spans_is_refused_as_incomplete(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    (run.dir / "verdicts.jsonl").unlink()
    result = cli(run)
    assert result.exit_code == 2 and REVIEW_INCOMPLETE in result.output and "verdicts.jsonl is missing" in result.output
    assert "1 graded spans have no verdict, in 1 recordings: " + run.ids[0] in result.output
    assert f"vi compare apply-review {run.run_id}" in result.output
    assert outputs(run) == []


def test_a_recording_without_a_graded_span_needs_no_verdict(run: Run) -> None:
    seed(run, [], formatting=2)
    (run.dir / "verdicts.jsonl").unlink()
    result = cli(run)
    assert result.exit_code == 0, result.output
    assert "Agent-user agreement rate (verdicts the user answered): n/a (0 of 0)." in read(run)


# ----------------------------------------------------------------------------------------------------------------
# The run itself, text-freedom of every message, and the integration through the command


def test_a_run_that_does_not_exist_is_refused(run: Run) -> None:
    result = runner.invoke(app, ["compare", "report", "no-such-run"])
    assert result.exit_code == 2 and SENTINEL not in result.output


def test_no_message_of_any_refusal_holds_transcript_text(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [BASE], graded=False)])
    messages = [cli(run).output]
    edit_lines(run, "verdicts.jsonl", lambda v: v[0].update(span_id="x"))
    messages.append(cli(run).output)
    (run.dir / evaluate.SPANS_FILE).write_text(f"{SENTINEL}\n", encoding="utf-8")
    messages.append(cli(run).output)
    (run.dir / evaluate.METRICS_FILE).write_text(SENTINEL, encoding="utf-8")
    messages.append(cli(run).output)
    assert all(m.strip() for m in messages)
    assert not any(SENTINEL in m for m in messages)


def test_the_report_command_writes_the_files_through_the_cli_with_the_key_numbers(run: Run) -> None:
    candidate_win(run)
    seed_tags(run)
    seed_signals(run)
    run.manifest["recordings"] = [
        {"recording_id": run.ids[0], "vad": {"dropped_chunks": 2, "unmatched_segments": 1, "error": None}}
    ]
    run.save()
    full = cli(run)
    aggregate = cli(run, "--aggregate-only")
    assert full.exit_code == 0 and aggregate.exit_code == 0
    assert outputs(run) == ["report-aggregate.md", "report.md"]
    text, agg = read(run), read(run, "report-aggregate.md")
    for needle in (
        f"| 1 | {FP32} | 9.6 |",
        f"| 2 | {BASE} | 10.0 |",
        "Agent-user agreement rate (verdicts the user answered): 1.000",
    ):
        assert needle in text or needle.lstrip("| ") in text
    assert "Agent-user agreement rate (verdicts the user answered): 1.000 (25 of 25)." in text
    assert text.split("## Appendix")[0] == agg.rstrip("\n") + "\n" or SENTINEL not in agg
    assert "## Tag agreement" in agg and "## Pipeline signals per transcript model" in agg
    assert "2 VAD chunks" in agg
    assert f"report {run.run_id}: recommend {FP32} (meaning errors per 1,000 words 9.6, baseline 10.0)" in full.output
    assert not list(run.dir.glob(".*.tmp"))


def test_report_is_registered_under_compare() -> None:
    result = runner.invoke(app, ["compare", "--help"])
    assert "report" in result.output


# ----------------------------------------------------------------------------------------------------------------
# Stale verdicts (`span_sha256`), the unchecked note, and the spans-by-tag table


def rewrite_spans(run: Run, edit: Callable[[list[dict[str, Any]]], Any]) -> None:
    """Change spans.jsonl as a `metrics` re-run could: the same ids and counts, other content."""
    path = run.dir / evaluate.SPANS_FILE
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]
    edit(items)
    write_lines(path, items)


def test_verdicts_of_spans_that_changed_since_the_review_are_refused_and_nothing_is_written(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    assert cli(run).exit_code == 0
    (run.dir / "report.md").unlink()
    rewrite_spans(run, lambda s: s[1]["texts"].update({BASE: f"{SENTINEL} another"}))  # a metrics re-run
    result = cli(run)
    assert result.exit_code == 2, result.output
    assert VERDICTS_INVALID in result.output and f"recording {run.ids[1]} span {run.ids[1]}:0:1" in result.output
    assert run.ids[0] not in result.output
    assert f"review-files {run.run_id} --force" in result.output and f"apply-review {run.run_id}" in result.output
    assert "changed since" in result.output and SENTINEL not in result.output and outputs(run) == []
    assert cli(run, "--aggregate-only").exit_code == 2 and outputs(run) == []


def test_a_changed_span_is_refused_even_when_a_regenerated_key_json_matches_it(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    rewrite_spans(run, lambda s: s[1]["texts"].update({BASE: f"{SENTINEL} another"}))
    spans = [json.loads(x) for x in (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").split("\n") if x]
    doc = {
        "schema_version": 2,
        "run_id": run.run_id,
        "recordings": {},
        "inputs": {s["recording_id"]: {s["id"]: review.span_fingerprint(s)} for s in spans},
    }  # what review-files --force writes
    (run.dir / review.KEY_FILE).write_text(json.dumps(doc), encoding="utf-8")
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and outputs(run) == []


@pytest.mark.parametrize(("field", "value"), [("start", 9.5), ("tags", ["domain_term"]), ("context", {})])
def test_a_change_of_any_fingerprinted_field_is_refused(run: Run, field: str, value: Any) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    rewrite_spans(run, lambda s: s[2].update({field: value}))
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and f"{run.ids[2]}:0:2" in result.output
    assert outputs(run) == []


def test_every_changed_span_is_named_with_its_recording(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    rewrite_spans(run, lambda s: [x.update(end=7.5) for x in s[:2]])
    result = cli(run)
    assert result.exit_code == 2 and "2 spans changed" in result.output
    for i in (0, 1):
        assert f"recording {run.ids[i]} span {run.ids[i]}:0:{i}" in result.output


def test_a_changed_span_gets_the_review_files_advice_before_the_consistency_and_completeness_checks(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    rewrite_spans(run, lambda s: s[0].update(end=7.5))
    edit_lines(run, "verdicts.jsonl", lambda v: (v[1].update(recording_id=run.ids[0]), v.pop()))  # also inconsistent
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and "review-files" in result.output
    assert REVIEW_INCOMPLETE not in result.output


@pytest.mark.parametrize("bad", [None, 7, ["a" * 64], "a" * 63, "A" * 64, "g" * 64, ""], ids=repr)
def test_a_malformed_span_sha256_is_refused(run: Run, bad: Any) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: v[1].update(span_sha256=bad))
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and f"{run.ids[1]}:0:1" in result.output
    assert outputs(run) == []


@pytest.mark.parametrize("bad_id", [["x:0:0"], {"id": "x"}, 7, None], ids=repr)
def test_a_verdict_id_that_is_not_a_string_is_refused_not_a_crash(run: Run, bad_id: Any) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: v[0].update(span_id=bad_id))  # its span_sha256 stays
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output  # a crash exits 1 with a traceback
    assert outputs(run) == []


def test_an_uppercase_copy_of_the_right_fingerprint_is_refused(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: v[0].update(span_sha256=v[0]["span_sha256"].upper()))
    assert cli(run).exit_code == 2 and outputs(run) == []


def test_a_repeated_verdict_span_id_is_refused(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: v.append(dict(v[0])))
    result = cli(run)
    assert result.exit_code == 2 and VERDICTS_INVALID in result.output and "repeats a span id" in result.output


def test_unchanged_spans_with_fingerprints_are_reported_without_the_unchecked_note(run: Run) -> None:
    seed(run, [G(i % 3, [FP32]) for i in range(4)])
    assert cli(run).exit_code == 0
    assert "carry no span fingerprint" not in read(run)


def test_legacy_verdicts_without_span_sha256_are_read_unchecked_and_the_report_says_so_with_the_count(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])], fingerprinted=False)
    rewrite_spans(run, lambda s: s[1]["texts"].update({BASE: f"{SENTINEL} another"}))  # not detectable
    result = cli(run, "--aggregate-only")
    assert result.exit_code == 0, result.output
    text = read(run, "report-aggregate.md")
    note = "3 recordings' verdicts carry no span fingerprint and could not be checked against spans.jsonl."
    assert note in text and SENTINEL not in text
    assert cli(run).exit_code == 0 and note in read(run)


def test_only_the_recordings_with_an_unfingerprinted_verdict_are_counted_unchecked(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE]), G(2, [BASE])])
    edit_lines(run, "verdicts.jsonl", lambda v: [x.pop("span_sha256") for x in v[2:]])  # both of recording 2
    assert cli(run).exit_code == 0
    assert "1 recordings' verdicts carry no span fingerprint" in read(run)


def test_a_recording_with_no_graded_spans_is_not_counted_unchecked(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(0, [FP32])], fingerprinted=False)  # recordings 1 and 2 have no graded span
    assert cli(run).exit_code == 0
    assert "1 recordings' verdicts carry no span fingerprint" in read(run)


def test_a_run_with_no_graded_spans_writes_the_report_without_key_json_or_verdicts(run: Run) -> None:
    seed(run, [], formatting=2, filler=1)
    assert not (run.dir / review.KEY_FILE).exists()
    (run.dir / "verdicts.jsonl").unlink()
    result = cli(run)
    assert result.exit_code == 0, result.output
    assert "carry no span fingerprint" not in read(run)


def test_a_run_with_only_the_baseline_writes_the_report_without_an_appendix(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(run, [G(0, [BASE]), G(1, [BASE])])
    original = report._models
    monkeypatch.setattr(report, "_models", lambda manifest: ([BASE], {BASE: original(manifest)[1][BASE]}))
    edit_json(run, evaluate.METRICS_FILE, lambda d: _only_baseline(d))
    edit_lines(run, evaluate.SPANS_FILE, lambda s: [x.update(contested_for=[]) for x in s])
    edit_lines(run, "verdicts.jsonl", lambda v: [x.update(correct_models=[BASE], agent_grade=[BASE]) for x in v])
    result = cli(run)
    assert result.exit_code == 0, result.output
    text = read(run)
    assert "**Outcome: keep the production model**" in text and "Appendix" not in text


def _only_baseline(doc: dict[str, Any]) -> None:
    doc["models"] = [BASE]
    doc["families"] = {BASE: doc["families"][BASE]}
    overall = doc["overall"]
    overall["words"] = {BASE: overall["words"][BASE]}
    overall["pairwise_wer"] = {BASE: {}}
    overall["loo_majority"] = {BASE: overall["loo_majority"][BASE]}
    overall["pathology"] = {BASE: overall["pathology"][BASE]}
    overall.pop("quantization")
    doc["per_recording"] = {rid: {"words": {BASE: v["words"][BASE]}} for rid, v in doc["per_recording"].items()}
    doc["runtime"] = {}


def test_the_tag_table_prints_the_known_tags_only(run: Run) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32]), G(2, [BASE])])
    edit_json(run, evaluate.METRICS_FILE, lambda d: d["overall"]["spans"]["by_tag"].update({"extra": f"{SENTINEL} x"}))
    assert cli(run).exit_code == 0
    text = read(run)
    assert SENTINEL not in text.split("## Appendix")[0] and "| domain_term | 1 |" in text
    assert "extra" not in text and "| hallucination_suspect | 0 |" in text


def test_a_tag_count_that_is_not_a_count_is_refused(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    edit_json(run, evaluate.METRICS_FILE, lambda d: d["overall"]["spans"]["by_tag"].update(domain_term=f"{SENTINEL}"))
    result = cli(run)
    assert result.exit_code == 2 and SPANS_MISSING in result.output and SENTINEL not in result.output


@pytest.mark.parametrize("char", LINE_CHARS, ids=LINE_CHAR_IDS)
def test_a_line_separator_in_a_span_or_a_verdict_text_does_not_split_the_record(run: Run, char: str) -> None:
    text = f"{SENTINEL}{char}{SENTINEL}"
    seed(run, [G(0, [FP32], text=text), G(1, [BASE]), G(2, [BASE])])
    records = [
        json.loads(line) for line in (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").split("\n") if line
    ]
    records[0]["texts"][BASE] = text
    write_real_spans(run.dir / evaluate.SPANS_FILE, records)
    written = [json.loads(x) for x in (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").split("\n") if x]
    verdicts = [json.loads(x) for x in (run.dir / "verdicts.jsonl").read_text(encoding="utf-8").split("\n") if x]
    for verdict, span in zip(verdicts, written, strict=False):
        verdict["span_sha256"] = review.span_fingerprint(span)
    (run.dir / "verdicts.jsonl").write_text(
        "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts), encoding="utf-8"
    )
    if json.dumps(char, ensure_ascii=False) == f'"{char}"':  # JSON escapes the other controls, these it writes raw
        assert char in (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8")
        assert char in (run.dir / "verdicts.jsonl").read_text(encoding="utf-8")
    result = cli(run)
    assert result.exit_code == 0, result.output
    appendix = read(run).split("## Appendix")[1]
    assert f"{BASE}: {text}" in appendix and f"correct text: {text}" in appendix
    assert SENTINEL not in result.output


# ----------------------------------------------------------------------------------------------------------------
# Displayed decision rates round half-up, as the ranking does (PR 35, Copilot)


def test_a_meaning_rate_on_a_half_boundary_is_shown_half_up_everywhere(run: Run) -> None:
    """33 errors in 4,000 words is 8.25 per 1,000: it ranks as 8.3, so table, aggregate and CLI line show 8.3."""
    seed(run, [G(i % 3, [m for m in MODELS if m != BASE]) for i in range(33)], words=[2000, 1000, 1000])
    result = cli(run)
    assert result.exit_code == 0
    assert "baseline 8.3); wrote" in result.output
    assert f" | {BASE} | 8.3 |" in read(run)
    assert cli(run, "--aggregate-only").exit_code == 0
    assert f" | {BASE} | 8.3 |" in read(run, "report-aggregate.md")


def test_a_difference_and_its_interval_are_shown_half_up(run: Run) -> None:
    assert report._rate1(8.25) == "8.3"
    assert report._rate1(-0.25, sign=True) == "-0.3"
    assert report._rate1(0.25, sign=True) == "+0.3"
    assert report._rate1(None) == report.NA
    assert report._ci((-0.25, 8.25)) == "-0.3 to 8.3"


def test_the_displayed_order_never_contradicts_the_recommendation(run: Run) -> None:
    """33/4,000 (8.25) and 33/3,990 (8.27) both rank as 8.3; fewer minor errors goes first; both show 8.3."""
    graded = [G(i % 3, [BASE]) for i in range(33)]
    graded += [G(i % 3, [FP32, WHISPER]) for i in range(45)]
    graded += [G(0, [BASE, WHISPER], severity="minor") for _ in range(3)]
    seed(run, graded, words=[2000, 1000, 1000])

    def fewer_words(doc: dict[str, Any]) -> None:
        doc["overall"]["words"][WHISPER] = 3990
        doc["per_recording"][run.ids[0]]["words"][WHISPER] = 1990

    edit_json(run, evaluate.METRICS_FILE, fewer_words)
    assert cli(run).exit_code == 0
    rows = [line for line in read(run).splitlines() if line.startswith("| 1 | ") or line.startswith("| 2 | ")]
    assert rows[0].startswith(f"| 1 | {WHISPER} | 8.3 |")
    assert rows[1].startswith(f"| 2 | {FP32} | 8.3 |")


# ----------------------------------------------------------------------------------------------------------------
# A missing key is not an allowed null (PR 35, Copilot)


def key_paths(node: Any, prefix: tuple[str | int, ...] = ()) -> list[tuple[str | int, ...]]:
    paths: list[tuple[str | int, ...]] = []
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else []
    for key, child in items:
        path = (*prefix, key)
        paths.append(path)
        paths += key_paths(child, path)
    return paths


def drop(doc: Any, path: tuple[str | int, ...]) -> None:
    for step in path[:-1]:
        doc = doc[step]
    del doc[path[-1]]


def label(path: tuple[str | int, ...]) -> str:
    return ".".join(str(p) for p in path)


def no_traceback(result: Any) -> bool:
    return result.exception is None or isinstance(result.exception, SystemExit)


METRICS_PATHS: list[tuple[str | int, ...]] = [
    ("overall", "unanimity", "rate"),
    ("overall", "pairwise_wer", BASE, FP32),
    ("overall", "loo_majority", BASE, "per_100"),
    ("overall", "quantization", "wer_fp32_vs_int8"),
    ("overall", "quantization", "wer_int8_vs_fp32"),
    ("overall", "spans", "per_1000_baseline_words", "minor"),
    ("overall", "confidence", WHISPER, "mean_avg_logprob"),
    ("overall", "confidence", WHISPER, "p10_avg_logprob"),
    ("runtime", FP32, "rtf"),
]


@pytest.mark.parametrize("path", METRICS_PATHS, ids=label)
def test_a_missing_nullable_metrics_field_is_refused_naming_the_file_and_field(
    run: Run, path: tuple[str | int, ...]
) -> None:
    seed(run, [G(0, [BASE]), G(1, [FP32])])
    edit_json(run, evaluate.METRICS_FILE, lambda d: drop(d, path))
    result = cli(run)
    assert result.exit_code == 2 and no_traceback(result)
    assert SPANS_MISSING in result.output and "metrics.json" in result.output and path[-1] in result.output
    assert outputs(run) == []


def seeded_metrics_paths(tmp_path: Path) -> list[tuple[str | int, ...]]:
    probe = Run(tmp_path)
    seed(probe, [G(0, [BASE])])
    return key_paths(json.loads((probe.dir / evaluate.METRICS_FILE).read_text(encoding="utf-8")))


def test_no_key_of_metrics_json_missing_gives_a_traceback(run: Run, tmp_path_factory: pytest.TempPathFactory) -> None:
    paths = seeded_metrics_paths(tmp_path_factory.mktemp("probe"))
    assert len(paths) > 100
    for path in paths:
        seed(run, [G(0, [BASE]), G(1, [FP32])])
        edit_json(run, evaluate.METRICS_FILE, lambda d, p=path: drop(d, p))  # type: ignore[misc]
        result = cli(run)
        assert no_traceback(result), label(path)
        assert result.exit_code in (0, 2), label(path)


TAG_PATHS: list[tuple[str | int, ...]] = [
    ("models_summary", BASE, "figures", "agreement_rate"),
    ("models_summary", BASE, "figures", "differs_from_baseline"),
    ("models_summary", BASE, "figures", "mean_target_confidence"),
    ("models_summary", FP32, "by_method", "bulk", "agreement_rate"),
    ("models_summary", FP32, "by_method", "single", "mean_target_confidence"),
    ("noise_floor", "baseline_repeat_disagreement"),
    ("noise_floor", "baseline_vs_stored_disagreement"),
]


@pytest.mark.parametrize("path", TAG_PATHS, ids=label)
def test_a_missing_tag_summary_field_gives_the_note_and_the_report_is_still_written(
    run: Run, path: tuple[str | int, ...]
) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run, edit=lambda d: drop(d, path))
    result = cli(run)
    assert result.exit_code == 0 and no_traceback(result)
    section = tag_section(run)
    assert "Not shown:" in section and f"{path[-1]} is missing" in section
    assert (run.dir / "report.md").exists()


def test_no_key_of_the_tag_summary_missing_gives_a_traceback(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run)
    for path in key_paths(json.loads((run.dir / "tags-summary.json").read_text(encoding="utf-8"))):
        seed_tags(run, edit=lambda d, p=path: drop(d, p))  # type: ignore[misc]
        result = cli(run)
        assert result.exit_code == 0 and no_traceback(result), label(path)


SIGNALS_PATHS: list[tuple[str | int, ...]] = [
    ("groups", 0, "model_version"),
    ("groups", 0, "transcription", "failure_rate"),
    ("groups", 0, "transcription", "rtf_median"),
    ("groups", 0, "transcription", "rtf_p90"),
    ("groups", 0, "tagging", "mean_confidence"),
    ("groups", 0, "tagging", "repaired_share"),
    ("groups", 0, "tagging", "buckets", "high", "share"),
    ("groups", 0, "review", "transcript_issue_rate"),
    ("groups", 0, "review", "discard_rate"),
    ("groups", 0, "review", "by_bucket", "high", "override_rate"),
    ("groups", 0, "review", "by_method", "bulk", "override_rate"),
]


@pytest.mark.parametrize("path", SIGNALS_PATHS, ids=label)
def test_a_missing_signals_field_gives_the_note_and_the_report_is_still_written(
    run: Run, path: tuple[str | int, ...]
) -> None:
    seed(run, [G(0, [BASE])])
    seed_signals(run, lambda d: drop(d, path))
    result = cli(run)
    assert result.exit_code == 0 and no_traceback(result)
    section = signals_section(run)
    assert "Not shown:" in section and f"{path[-1]} is missing" in section
    assert (run.dir / "report.md").exists()


def test_no_key_of_signals_json_missing_gives_a_traceback(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_signals(run)
    for path in key_paths(json.loads((run.dir / "signals.json").read_text(encoding="utf-8"))):
        seed_signals(run, lambda d, p=path: drop(d, p))  # type: ignore[misc]
        result = cli(run)
        assert result.exit_code == 0 and no_traceback(result), label(path)


def test_explicit_nulls_stay_allowed_in_the_three_inputs(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run, edit=lambda d: d["models_summary"][BASE]["figures"].update(agreement_rate=None))
    seed_signals(run)
    assert cli(run).exit_code == 0
    assert "Not shown" not in tag_section(run) and "Not shown" not in signals_section(run)


def test_a_differs_from_baseline_that_is_not_a_count_gives_the_note(run: Run) -> None:
    seed(run, [G(0, [BASE])])
    seed_tags(run, edit=lambda d: d["models_summary"][FP32]["figures"].update(differs_from_baseline="x"))
    assert cli(run).exit_code == 0
    assert "differs_from_baseline is missing or not a count" in tag_section(run)
