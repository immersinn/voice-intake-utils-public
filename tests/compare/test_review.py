# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare review-files` and the review-file parser (tasks 5.1, 5.2): layout, blinding, skip rule, round trips.

Run folders are built in tmp with `test_evaluate.Run`. Span records are written directly where a scenario needs exact
counts. Texts carry the sentinel `zebracorn`: it reaches the review file (review material) and never a message.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from voiceintake.cli import app
from voiceintake.compare import evaluate, registry, review
from voiceintake.compare.aligned import Span
from voiceintake.compare.errors import KEY_INVALID, REVIEW_INVALID, SPANS_MISSING, CompareError
from voiceintake.compare.review import Answer, ReviewParseError
from voiceintake.compare.spans import write_spans as write_spans_file

from .test_evaluate import BASE, SENTINEL, Run

runner = CliRunner()
LABELS = ("a", "b", "c", "d", "e", "f")


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    made = Run(tmp_path)
    monkeypatch.setattr(review, "get_settings", lambda: made.settings)
    return made


def span_rec(
    rid: str, seg: int, n: int, start: float, cls: str, text: str = "word", tags: list[str] | None = None
) -> dict[str, Any]:
    keys = [BASE, *(e.key for e in registry.CANDIDATES)]
    return {
        "id": f"{rid}:{seg}:{n}",
        "recording_id": rid,
        "segment": seg,
        "n": n,
        "columns": [0, 0],
        "start": start,
        "end": start + 1.5,
        "class": cls,
        "tags": tags or [],
        "texts": {k: (text if i % 2 else "") for i, k in enumerate(keys)},
        "norm": {k: "" for k in keys},
        "context": {k: {"before": f"before {k[:2]}", "after": "after"} for k in keys},
    }


def write_spans(run: Run, records: list[dict[str, Any]]) -> None:
    (run.dir / evaluate.SPANS_FILE).write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


# Characters `str.splitlines()` splits on, that `json.dumps(ensure_ascii=False)` writes raw inside a line
LINE_CHARS = ["\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"]
LINE_CHAR_IDS = [f"U+{ord(c):04X}" for c in LINE_CHARS]


def write_real_spans(path: Path, records: list[dict[str, Any]]) -> None:
    """Write span records with the real `write_spans` (raw non-ASCII, one `\\n` per record); `contested_for` is kept."""
    spans = [
        Span(
            id=r["id"],
            recording_id=r["recording_id"],
            segment=r["segment"],
            n=r["n"],
            first_column=r["columns"][0],
            last_column=r["columns"][1],
            start=r["start"],
            end=r["end"],
            span_class=r["class"],
            tags=tuple(r["tags"]),
            texts=r["texts"],
            norm={k: tuple(v.split()) if isinstance(v, str) else tuple(v) for k, v in r["norm"].items()},
            context={
                k: (c["before"], c["after"]) if isinstance(c, dict) else (c[0], c[1]) for k, c in r["context"].items()
            },
        )
        for r in records
    ]
    extra = {r["id"]: {"contested_for": r["contested_for"]} for r in records if "contested_for" in r}
    write_spans_file(path, spans, extra)


def review_path(run: Run, rid: str) -> Path:
    return run.dir / "review" / f"{rid}.md"


def cli(run: Run, *args: str) -> Result:
    return runner.invoke(app, ["compare", "review-files", run.run_id, *args])


def generate(run: Run, *, force: bool = False) -> review.ReviewFilesResult:
    return review.execute_review_files(run.settings, run.run_id, force=force)


@pytest.fixture
def metrics_run(run: Run) -> Run:
    evaluate.execute_metrics(run.settings, run.run_id)
    return run


def layout_run(run: Run) -> str:
    rid = run.ids[0]
    records = [span_rec(rid, 3 - i % 3, i, 10.0 + 7 * (4 - i), "material", f"m{i}") for i in range(5)]
    records += [span_rec(rid, 0, i, 1.0 + i, "minor", f"n{i}") for i in range(9)]
    records.append(span_rec(rid, 9, 0, 50.0, "formatting"))
    write_spans(run, records)
    return rid


def test_review_file_layout(metrics_run: Run) -> None:
    rid = layout_run(metrics_run)
    generate(metrics_run)
    text = review_path(metrics_run, rid).read_text(encoding="utf-8")
    assert text.startswith("# REC0.mp3\n")
    headings = [line for line in text.splitlines() if line.startswith("## ") and "Minor" not in line]
    assert len(headings) == 5
    assert all(h.startswith("## REC0.mp3 · seg ") and h.endswith("material") for h in headings)
    starts = [h.split(" · ")[3].split("–")[0] for h in headings]
    assert starts == sorted(starts)
    rows = [line for line in text.split("## Minor spans")[1].splitlines() if line.startswith("| seg ")]
    assert len(rows) == 9
    assert "formatting" not in text
    parsed = review.parse_review_file(review_path(metrics_run, rid))
    assert [i.kind for i in parsed.items] == ["material"] * 5 + ["minor"] * 9
    assert parsed.labels == LABELS
    assert parsed.items[0].span_id.startswith(f"{rid}:")


def test_heading_format_and_times(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    rec = span_rec(rid, 7, 2, 192.4, "material", tags=["domain_term"])
    rec["end"] = 195.0
    write_spans(metrics_run, [rec])
    generate(metrics_run)
    text = review_path(metrics_run, rid).read_text(encoding="utf-8")
    assert "## REC0.mp3 · seg 7 · span 2 · 03:12.4–03:15.0 · material, domain_term\n" in text
    assert review.parse_review_file(review_path(metrics_run, rid)).items[0].span_id == f"{rid}:7:2"


def test_no_model_names_and_key_json(metrics_run: Run) -> None:
    rid = layout_run(metrics_run)
    generate(metrics_run)
    models = [BASE, *(e.key for e in registry.CANDIDATES)]
    secrets = [*models, *(e.family for e in registry.CANDIDATES), *(e.repo for e in registry.CANDIDATES)]
    for path in (metrics_run.dir / "review").glob("*.md"):
        text = path.read_text(encoding="utf-8").lower()
        assert not [s for s in secrets if s.lower() in text], path.name
    key = json.loads((metrics_run.dir / "key.json").read_text(encoding="utf-8"))
    assert key["schema_version"] == 2 and key["run_id"] == metrics_run.run_id
    assert set(key["recordings"]) == set(metrics_run.ids) == set(key["inputs"])
    for mapping in key["recordings"].values():
        assert list(mapping) == list(LABELS) and sorted(mapping.values()) == sorted(models)
    assert rid in key["recordings"]
    records = [json.loads(line) for line in (metrics_run.dir / evaluate.SPANS_FILE).read_text().splitlines()]
    reviewable = {r["id"]: review.span_fingerprint(r) for r in records if r["class"] in ("material", "minor")}
    assert key["inputs"][rid] == reviewable and len(reviewable) == 14  # the formatting span has none


def test_shuffle_is_deterministic_and_differs_between_recordings(metrics_run: Run) -> None:
    generate(metrics_run)
    first = (metrics_run.dir / "key.json").read_text(encoding="utf-8")
    generate(metrics_run, force=True)
    assert (metrics_run.dir / "key.json").read_text(encoding="utf-8") == first
    maps = json.loads(first)["recordings"]
    assert len({json.dumps(m) for m in maps.values()}) > 1
    keys = [BASE, *(e.key for e in registry.CANDIDATES)]
    assert review.blind_labels("r", "x", keys) == review.blind_labels("r", "x", list(reversed(keys)))


def test_sentinel_reaches_file_not_output(metrics_run: Run) -> None:
    result = cli(metrics_run)
    assert result.exit_code == 0, result.output
    assert SENTINEL not in result.output and "zebra corn" not in result.output
    texts = [p.read_text(encoding="utf-8") for p in (metrics_run.dir / "review").glob("*.md")]
    assert any(SENTINEL in t or "zebra corn" in t for t in texts)
    assert f"{len(metrics_run.ids)} written, 0 skipped" in result.output


def test_end_to_end_files_parse(metrics_run: Run) -> None:
    result = generate(metrics_run)
    assert result.written == metrics_run.ids
    for rid in metrics_run.ids:
        parsed = review.parse_review_file(review_path(metrics_run, rid))
        assert parsed.recording_id == rid
        assert all(i.agent_grade is None and i.answer == Answer("blank") for i in parsed.items)


def test_recording_without_reviewable_spans(metrics_run: Run) -> None:
    write_spans(metrics_run, [span_rec(metrics_run.ids[0], 0, 0, 1.0, "filler")])
    generate(metrics_run)
    path = review_path(metrics_run, metrics_run.ids[0])
    assert "No reviewable spans" in path.read_text(encoding="utf-8")
    assert review.parse_review_file(path).items == []
    assert not review.has_entries(path)


def test_nothing_marker_for_empty_text(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    write_spans(metrics_run, [span_rec(rid, 0, 0, 1.0, "material"), span_rec(rid, 0, 1, 5.0, "minor")])
    generate(metrics_run)
    text = review_path(metrics_run, rid).read_text(encoding="utf-8")
    assert (
        text.count("(nothing)") >= 6
    )  # three of six labels are empty, in the table and the context, plus the minor row


def test_regeneration_skips_filled_files_and_force_overwrites(metrics_run: Run) -> None:
    layout_run(metrics_run)
    generate(metrics_run)
    rid = metrics_run.ids[0]
    path = review_path(metrics_run, rid)
    original = path.read_text(encoding="utf-8")
    assert not review.has_entries(path)
    path.write_text(original.replace("**Answer:**\n", "**Answer:** unsure\n", 1), encoding="utf-8")
    edited = path.read_text(encoding="utf-8")
    result = generate(metrics_run)
    assert rid in result.skipped and rid not in result.written
    assert path.read_text(encoding="utf-8") == edited
    result = generate(metrics_run, force=True)
    assert rid in result.written and path.read_text(encoding="utf-8") == original
    path.write_text(original.replace("|  |  |  |  |  |", "| b |  |  |  |  |", 1), encoding="utf-8")  # a minor cell
    assert review.has_entries(path)
    out = cli(metrics_run)
    assert f"skipped {rid}" in out.output
    assert review.has_entries(metrics_run.dir / "missing.md")  # unreadable counts as filled


@pytest.mark.parametrize("remove", ["spans", "metrics"])
def test_spans_missing_refusal_writes_nothing(metrics_run: Run, remove: str) -> None:
    (metrics_run.dir / (evaluate.SPANS_FILE if remove == "spans" else evaluate.METRICS_FILE)).unlink()
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == SPANS_MISSING and err.value.exit_code == 2
    assert not (metrics_run.dir / "review").exists() and not (metrics_run.dir / "key.json").exists()
    out = cli(metrics_run)
    assert out.exit_code == 2 and "vi compare metrics" in out.output


def test_unusable_span_record_refused(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    bad = span_rec(rid, 0, 0, 1.0, "material")
    del bad["texts"]
    write_spans(metrics_run, [bad])
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == SPANS_MISSING and not (metrics_run.dir / "key.json").exists()


# ---- parser: fields, answers, errors


def filled(path: Path, **fields: str) -> None:
    """Fill field lines of every section in a file: `Agent_grade="b"` style keys use underscores."""
    text = path.read_text(encoding="utf-8")
    for name, value in fields.items():
        label = name.replace("_", " ")
        text = text.replace(f"**{label}:**\n", f"**{label}:** {value}\n")
    path.write_text(text, encoding="utf-8")


def one_span_file(run: Run, cls: str) -> Path:
    rid = run.ids[0]
    write_spans(run, [span_rec(rid, 4, 1, 3.0, cls)])
    generate(run)
    return review_path(run, rid)


def test_section_round_trip(metrics_run: Run) -> None:
    path = one_span_file(metrics_run, "material")
    filled(
        path,
        Agent_grade="B, d",
        Confidence="HIGH",
        Severity="Meaning",
        Rationale="why | because",
        Clip="[clip](x)",
        Default="(b, d)",
        Answer="a ,c",
    )
    item = review.parse_review_file(path).items[0]
    assert item.span_id == f"{metrics_run.ids[0]}:4:1" and item.kind == "material"
    assert item.agent_grade == ("b", "d") and item.confidence == "high" and item.severity == "meaning"
    assert item.rationale == "why | because" and item.clip == "[clip](x)" and item.default == ("b", "d")
    assert item.answer == Answer("labels", labels=("a", "c"))


def test_minor_row_round_trip(metrics_run: Run) -> None:
    path = one_span_file(metrics_run, "minor")
    text = path.read_text(encoding="utf-8").replace(
        "|  |  |  |  |  |", "| none | Low |  | (none) | none: the \\| text |"
    )
    path.write_text(text, encoding="utf-8")
    item = review.parse_review_file(path).items[0]
    assert item.kind == "minor" and item.severity is None and item.rationale is None
    assert item.agent_grade == () and item.confidence == "low" and item.default == ()
    assert item.answer == Answer("none", text="the | text") and item.clip is None


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("", Answer("blank")),
        ("  ", Answer("blank")),
        ("b", Answer("labels", labels=("b",))),
        ("A,  C ,a", Answer("labels", labels=("a", "c"))),
        ("none: it said zebracorn", Answer("none", text="it said zebracorn")),
        ("None:x:y", Answer("none", text="x:y")),
        ("UNSURE", Answer("unsure")),
        ("Default", Answer("default")),
        (" default ", Answer("default")),
    ],
)
def test_answer_forms(text: str, answer: Answer) -> None:
    assert review.parse_answer(text, LABELS) == answer


@pytest.mark.parametrize(
    "text", ["maybe b?", "z", "a,,b", "none:", "none:  ", "none", "unsure: b", "a b", "default: b", "(b)", "default b"]
)
def test_answer_failures(text: str) -> None:
    with pytest.raises(ValueError) as err:
        review.parse_answer(text, LABELS)
    assert "maybe" not in str(err.value)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("Answer", "maybe b?"),
        ("Answer", "z"),
        ("Answer", "none:"),
        ("Confidence", "very"),
        ("Severity", "huge"),
        ("Agent grade", "q"),
        ("Default", "b"),
        ("Default", "()"),
    ],
)
def test_section_errors_name_file_and_span(metrics_run: Run, field_name: str, value: str) -> None:
    path = one_span_file(metrics_run, "material")
    filled(path, **{field_name.replace(" ", "_"): value})
    with pytest.raises(ReviewParseError) as err:
        review.parse_review_file(path)
    message = str(err.value)
    assert err.value.code == REVIEW_INVALID and err.value.exit_code == 2
    assert path.name in message and f"{metrics_run.ids[0]}:4:1" in message and field_name in message
    assert value not in message.replace(field_name, "")


def test_minor_row_errors(metrics_run: Run) -> None:
    path = one_span_file(metrics_run, "minor")
    good = path.read_text(encoding="utf-8")
    path.write_text(good.replace("|  |  |  |  |  |", "|  |  |  |  | maybe b? |"), encoding="utf-8")
    with pytest.raises(ReviewParseError) as err:
        review.parse_review_file(path)
    assert (
        path.name in str(err.value) and f"{metrics_run.ids[0]}:4:1" in str(err.value) and "maybe" not in str(err.value)
    )
    path.write_text(good.replace("|  |  |  |  |  |", "|  |  |"), encoding="utf-8")  # too few cells
    with pytest.raises(ReviewParseError, match="malformed"):
        review.parse_review_file(path)
    path.write_text(good.replace("| seg 4 · span 1 ·", "| nonsense ·"), encoding="utf-8")
    with pytest.raises(ReviewParseError, match="malformed"):
        review.parse_review_file(path)
    path.write_text(good.replace("| Agent grade |", "| Grade |"), encoding="utf-8")
    with pytest.raises(ReviewParseError, match="header"):
        review.parse_review_file(path)


def test_structure_errors(metrics_run: Run) -> None:
    path = one_span_file(metrics_run, "material")
    good = path.read_text(encoding="utf-8")
    path.write_text(good.replace("**Severity:**\n", ""), encoding="utf-8")
    with pytest.raises(ReviewParseError, match="Severity.*missing"):
        review.parse_review_file(path)
    path.write_text(good.replace("**Severity:**\n", "**Severity:**\n**Severity:**\n"), encoding="utf-8")
    with pytest.raises(ReviewParseError, match="repeated"):
        review.parse_review_file(path)
    section = good[good.index("## REC0") : good.index("**Answer:**") + len("**Answer:**\n")]
    path.write_text(good + "\n" + section, encoding="utf-8")
    with pytest.raises(ReviewParseError, match="more than once"):
        review.parse_review_file(path)
    path.write_text(good + "\n## Something else\n", encoding="utf-8")
    with pytest.raises(ReviewParseError, match="heading"):
        review.parse_review_file(path)
    path.write_text(
        good.replace("| a | ", "| a2 | ", 1).replace("| --- | --- |\n", "| --- | --- |\n", 1), encoding="utf-8"
    )
    assert review.parse_review_file(path).labels[0] == "a2"  # labels come from the table, validity is checked later
    no_table = "\n".join(line for line in good.splitlines() if not line.startswith("|")) + "\n"
    path.write_text(no_table, encoding="utf-8")
    with pytest.raises(ReviewParseError, match="label table"):
        review.parse_review_file(path)
    with pytest.raises(ReviewParseError, match="cannot be read"):
        review.parse_review_file(path.parent / "nope.md")


def test_labels_must_agree_between_tables(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    write_spans(metrics_run, [span_rec(rid, 0, 0, 1.0, "material"), span_rec(rid, 0, 1, 5.0, "minor")])
    generate(metrics_run)
    path = review_path(metrics_run, rid)
    path.write_text(path.read_text(encoding="utf-8").replace("| span | a |", "| span | x |"), encoding="utf-8")
    with pytest.raises(ReviewParseError, match="labels differ"):
        review.parse_review_file(path)


def test_markdown_escaping_keeps_tables_parseable(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    nasty = "a|b *c* _d_ \\e `f`"
    write_spans(metrics_run, [span_rec(rid, 0, 0, 1.0, "material", nasty), span_rec(rid, 0, 1, 5.0, "minor", nasty)])
    generate(metrics_run)
    path = review_path(metrics_run, rid)
    text = path.read_text(encoding="utf-8")
    assert "a\\|b \\*c\\* \\_d\\_ \\\\e \\`f\\`" in text and "a|b" not in text
    parsed = review.parse_review_file(path)
    assert len(parsed.items) == 2 and parsed.labels == LABELS


def test_set_clips_links_the_clips_of_a_file_saved_with_cr_only_endings(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    write_spans(metrics_run, [span_rec(rid, 2, 0, 1.0, "material")])
    generate(metrics_run)
    text = review_path(metrics_run, rid).read_text(encoding="utf-8")
    cr_text = text.replace("\n", "\r")
    span = f"{rid}:2:0"
    out = review.set_clips(cr_text, rid, {span: review.clip_link(span)})
    assert review.clip_link(span) in out and "\n" not in out
    assert out == review.set_clips(text, rid, {span: review.clip_link(span)}).replace("\n", "\r")


def test_set_clips_changes_only_clip_values(metrics_run: Run) -> None:
    rid = metrics_run.ids[0]
    write_spans(
        metrics_run,
        [span_rec(rid, 2, 0, 1.0, "material"), span_rec(rid, 3, 0, 5.0, "minor"), span_rec(rid, 3, 1, 6.0, "minor")],
    )
    generate(metrics_run)
    path = review_path(metrics_run, rid)
    filled(path, Agent_grade="b", Confidence="low", Severity="minor", Rationale="r *x*", Default="(b)", Answer="unsure")
    text = path.read_text(encoding="utf-8")
    text = text.replace("|  |  |  |  |  |", "| b | low |  | (b) | unsure |", 1).replace("\n", "\r\n", 1)
    path.write_text(text, encoding="utf-8")
    before = review.parse_review_file(path)
    first, second = f"{rid}:2:0", f"{rid}:3:0"
    out = review.set_clips(
        text, rid, {first: review.clip_link(first), second: review.clip_link(second), f"{rid}:9:9": "x"}
    )
    path.write_text(out, encoding="utf-8")
    after = review.parse_review_file(path)
    by_id = {i.span_id: i for i in after.items}
    assert by_id[first].clip == review.clip_link(first) and by_id[second].clip == review.clip_link(second)
    assert by_id[f"{rid}:3:1"].clip is None
    for old, new in zip(before.items, after.items, strict=True):
        assert old.__class__(**{**old.__dict__, "clip": None}) == new.__class__(**{**new.__dict__, "clip": None})
    stripped = out.replace(review.clip_link(first), "").replace(review.clip_link(second), "")
    assert len(stripped.splitlines()) == len(text.splitlines())
    assert review.set_clips(out, rid, {}) == out
    assert out.splitlines(keepends=True)[0].endswith("\r\n")
    assert [a for a, b in zip(text.splitlines(), out.splitlines(), strict=True) if a != b] == [
        a for a in text.splitlines() if a.startswith(("**Clip:**", "| seg 3 · span 0"))
    ]


def test_failed_write_leaves_no_temp_file(metrics_run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(review.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        generate(metrics_run)
    assert list((metrics_run.dir / "review").iterdir()) == []


def _filled_section_run(run: Run) -> tuple[str, Path]:
    rid = layout_run(run)
    generate(run)
    return rid, review_path(run, rid)


@pytest.mark.parametrize("name", ["Answer", "Default", "Rationale", "Agent grade"])
def test_value_on_the_line_below_a_field_is_refused(metrics_run: Run, name: str) -> None:
    rid, path = _filled_section_run(metrics_run)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f"**{name}:**\n", f"**{name}:**\nzebracorn b\n", 1), encoding="utf-8")
    with pytest.raises(ReviewParseError) as err:
        review.parse_review_file(path)
    assert err.value.code == REVIEW_INVALID and "text outside a field line" in str(err.value)
    assert f"{rid}.md span {rid}:" in str(err.value) and SENTINEL not in str(err.value)
    assert "zebracorn" not in str(err.value)


def test_text_after_the_minor_table_is_refused(metrics_run: Run) -> None:
    _rid, path = _filled_section_run(metrics_run)
    path.write_text(path.read_text(encoding="utf-8") + "\nstray note\n", encoding="utf-8")
    with pytest.raises(ReviewParseError) as err:
        review.parse_review_file(path)
    assert "text outside the minor table" in str(err.value) and "stray" not in str(err.value)


def test_generated_and_filled_files_still_parse(metrics_run: Run) -> None:
    _rid, path = _filled_section_run(metrics_run)
    assert len(review.parse_review_file(path).items) == 14
    path.write_text(path.read_text(encoding="utf-8").replace("**Answer:**\n", "**Answer:** b\n", 1), encoding="utf-8")
    assert review.parse_review_file(path).items[0].answer.labels == ("b",)


def test_huge_number_in_a_heading_or_row_is_a_clean_error(metrics_run: Run) -> None:
    _rid, path = _filled_section_run(metrics_run)
    original = path.read_text(encoding="utf-8")
    digits = "9" * 5000
    path.write_text(re.sub(r" · seg \d+ · span", f" · seg {digits} · span", original, count=1), encoding="utf-8")
    with pytest.raises(ReviewParseError):
        review.parse_review_file(path)
    path.write_text(original.replace("| seg 0 · span 0", f"| seg {digits} · span 0", 1), encoding="utf-8")
    with pytest.raises(ReviewParseError):
        review.parse_review_file(path)
    assert review.set_clips(original, "x", {"x:1:1": "v"}) == original


def _change_models(run: Run) -> None:
    path = run.dir / "metrics.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["models"] = doc["models"][:-1]
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_changed_models_refuse_when_a_graded_file_is_skipped(metrics_run: Run) -> None:
    rid, path = _filled_section_run(metrics_run)
    path.write_text(path.read_text(encoding="utf-8").replace("**Answer:**\n", "**Answer:** b\n", 1), encoding="utf-8")
    key_before = (metrics_run.dir / "key.json").read_text(encoding="utf-8")
    file_before = path.read_text(encoding="utf-8")
    _change_models(metrics_run)
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == KEY_INVALID and err.value.exit_code == 2
    assert rid in str(err.value) and "models changed" in str(err.value)
    assert (metrics_run.dir / "key.json").read_text(encoding="utf-8") == key_before
    assert path.read_text(encoding="utf-8") == file_before
    out = cli(metrics_run)
    assert out.exit_code == 2 and KEY_INVALID in out.output
    result = generate(metrics_run, force=True)
    assert rid in result.written
    assert (metrics_run.dir / "key.json").read_text(encoding="utf-8") != key_before


def test_unchanged_models_keep_the_stored_entry(metrics_run: Run) -> None:
    rid, path = _filled_section_run(metrics_run)
    path.write_text(path.read_text(encoding="utf-8").replace("**Answer:**\n", "**Answer:** b\n", 1), encoding="utf-8")
    key_before = (metrics_run.dir / "key.json").read_text(encoding="utf-8")
    assert rid in generate(metrics_run).skipped
    assert (metrics_run.dir / "key.json").read_text(encoding="utf-8") == key_before


# ---- Copilot round 1 on PR 28 (row 69)


def _edit_metrics(run: Run, **changes: Any) -> None:
    path = run.dir / evaluate.METRICS_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update(changes)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_metrics_for_another_run_refused(metrics_run: Run) -> None:
    _edit_metrics(metrics_run, run_id="another-run")
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == SPANS_MISSING and "another run" in str(err.value)
    assert not (metrics_run.dir / "review").exists() and not (metrics_run.dir / "key.json").exists()


@pytest.mark.parametrize("entry", ["../report", "absolute", "not-in-sample", 7, "dup"])
def test_included_ids_must_be_sample_recordings(metrics_run: Run, entry: Any) -> None:
    ids = list(metrics_run.ids)
    outside = metrics_run.dir.parent / "escape"
    entry = str(outside) if entry == "absolute" else entry
    _edit_metrics(metrics_run, recordings_included=[*ids, ids[0]] if entry == "dup" else [*ids, entry])
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == SPANS_MISSING
    assert not (metrics_run.dir / "review").exists() and not (metrics_run.dir / "report.md").exists()
    assert not outside.with_suffix(".md").exists()


@pytest.mark.parametrize("models", [[], ["a", "a"], ["a", ""], ["a", 3], ["a", {}], ["a", []]])
def test_unusable_model_list_refused(metrics_run: Run, models: list[Any]) -> None:
    _edit_metrics(metrics_run, models=models)
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == SPANS_MISSING and not (metrics_run.dir / "key.json").exists()


@pytest.mark.parametrize("damage", ["entry", "file"])
def test_skipped_graded_file_needs_its_stored_key_entry(metrics_run: Run, damage: str) -> None:
    rid, path = _filled_section_run(metrics_run)
    path.write_text(path.read_text(encoding="utf-8").replace("**Answer:**\n", "**Answer:** b\n", 1), encoding="utf-8")
    key_path = metrics_run.dir / "key.json"
    if damage == "entry":
        doc = json.loads(key_path.read_text(encoding="utf-8"))
        del doc["recordings"][rid]
        key_path.write_text(json.dumps(doc), encoding="utf-8")
    else:
        key_path.write_text("{not json", encoding="utf-8")
    key_before, file_before = key_path.read_text(encoding="utf-8"), path.read_text(encoding="utf-8")
    with pytest.raises(CompareError) as err:
        generate(metrics_run)
    assert err.value.code == KEY_INVALID and rid in str(err.value) and "--force" in str(err.value)
    assert key_path.read_text(encoding="utf-8") == key_before and path.read_text(encoding="utf-8") == file_before
    assert rid in generate(metrics_run, force=True).written


def test_unparseable_or_hidden_entries_protect_the_file(metrics_run: Run) -> None:
    rid, path = _filled_section_run(metrics_run)
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("**Agent grade:**\n", "**Agent grade:**\nb\n", 1), encoding="utf-8")
    assert review.has_entries(path)  # a grade on the next line: the file no longer parses
    hidden = original.replace(" · material", " · materiel", 1).replace("**Answer:**\n", "**Answer:** b\n", 1)
    path.write_text(hidden, encoding="utf-8")
    assert review.has_entries(path)  # a broken heading hides a filled field from the section scan
    edited = path.read_text(encoding="utf-8")
    assert rid in generate(metrics_run).skipped and path.read_text(encoding="utf-8") == edited


def test_duplicate_label_refused(metrics_run: Run) -> None:
    path = one_span_file(metrics_run, "material")
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    row = next(i for i, line in enumerate(lines) if line.startswith("| a |"))
    path.write_text("".join([*lines[: row + 1], lines[row], *lines[row + 1 :]]), encoding="utf-8")
    with pytest.raises(ReviewParseError) as err:
        review.parse_review_file(path)
    assert "more than once" in str(err.value)


def test_collecting_parser_names_every_failing_span(metrics_run: Run) -> None:
    layout_run(metrics_run)
    generate(metrics_run)
    path = review_path(metrics_run, metrics_run.ids[0])
    text = path.read_text(encoding="utf-8").replace("**Confidence:**\n", "**Confidence:** sure\n", 2)
    path.write_text(text.replace("|  |  |  |  |  |", "| zz |  |  |  |  |", 1), encoding="utf-8")
    errors: list[ReviewParseError] = []
    parsed = review.parse_review_file(path, errors)
    assert len(errors) == 3 and len({e.span_id for e in errors}) == 3
    assert len(parsed.items) == 14 - 3
    with pytest.raises(ReviewParseError):
        review.parse_review_file(path)


@pytest.mark.parametrize("delete", ["heading", "separator"])
def test_minor_only_file_with_a_deleted_heading_or_separator_is_protected(metrics_run: Run, delete: str) -> None:
    """Copilot round 2 on PR 28 (row 69): a graded minor row counts wherever it sits."""
    path = one_span_file(metrics_run, "minor")
    text = path.read_text(encoding="utf-8").replace("|  |  |  |  |  |", "| b | high |  | (b) |  |", 1)
    lines = text.splitlines(keepends=True)
    head = lines.index(review.MINOR_HEADING + "\n")
    drop = head if delete == "heading" else next(i for i in range(head, len(lines)) if lines[i].startswith("| ---"))
    path.write_text("".join(lines[:drop] + lines[drop + 1 :]), encoding="utf-8")
    assert review.has_entries(path)
    edited = path.read_text(encoding="utf-8")
    assert metrics_run.ids[0] in generate(metrics_run).skipped and path.read_text(encoding="utf-8") == edited


# ---- Task 6.6: input fingerprints in key.json (Copilot round 2 on PR 28; rows 70 and 71)


def edit_span(run: Run, span_id: str, **changes: Any) -> None:
    """Change fields of one spans.jsonl record, as a `metrics` re-run could (an id kept, its content new)."""
    path = run.dir / evaluate.SPANS_FILE
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    hit = [r for r in records if r["id"] == span_id]
    assert len(hit) == 1
    hit[0].update(changes)
    write_spans(run, records)


def add_span(run: Run, record: dict[str, Any]) -> None:
    path = run.dir / evaluate.SPANS_FILE
    write_spans(run, [*(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()), record])


def drop_span(run: Run, span_id: str) -> None:
    path = run.dir / evaluate.SPANS_FILE
    write_spans(run, [r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines()) if r["id"] != span_id])


def edit_key(run: Run, change: Any) -> None:
    path = run.dir / "key.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_span_fingerprint_covers_the_rendered_fields_only() -> None:
    record = span_rec("rec", 2, 1, 3.0, "material", SENTINEL, tags=["domain_term"])
    fingerprint = review.span_fingerprint(record)
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint) and SENTINEL not in fingerprint
    assert review.span_fingerprint(dict(reversed(list(record.items())))) == fingerprint  # key order does not count
    for name in review.FINGERPRINT_FIELDS:
        changed = {**record, name: {"other": 1}}
        assert review.span_fingerprint(changed) != fingerprint, name
    for name in ("norm", "columns", "recording_id"):  # not rendered
        assert review.span_fingerprint({**record, name: "other"}) == fingerprint, name
    surrogate = review.span_fingerprint({**record, "texts": {BASE: "\ud800"}})  # from JSON `"\\ud800"`; no crash
    assert surrogate != fingerprint and re.fullmatch(r"[0-9a-f]{64}", surrogate)
    missing = {k: v for k, v in record.items() if k != "context"}
    assert review.span_fingerprint(missing) == review.span_fingerprint({**record, "context": None})


def _graded_layout(run: Run) -> tuple[str, Path]:
    rid, path = _filled_section_run(run)
    path.write_text(path.read_text(encoding="utf-8").replace("**Answer:**\n", "**Answer:** b\n", 1), encoding="utf-8")
    return rid, path


def _refused_unchanged(run: Run, rid: str, path: Path, words: str) -> None:
    key_path = run.dir / "key.json"
    key_before, file_before = key_path.read_bytes(), path.read_bytes()
    with pytest.raises(CompareError) as err:
        generate(run)
    assert err.value.code == KEY_INVALID and err.value.exit_code == 2, str(err.value)
    assert rid in str(err.value) and words in str(err.value) and SENTINEL not in str(err.value)
    assert key_path.read_bytes() == key_before and path.read_bytes() == file_before
    assert not list(key_path.parent.glob(".key.json*"))


@pytest.mark.parametrize(
    "change",
    ["text", "start", "end", "class", "tags", "context", "added", "removed"],
)
def test_changed_spans_refuse_when_a_graded_file_is_skipped(metrics_run: Run, change: str) -> None:
    rid, path = _graded_layout(metrics_run)
    first = f"{rid}:3:0"  # a material span of layout_run
    if change == "text":
        edit_span(metrics_run, first, texts={BASE: SENTINEL})
    elif change in ("start", "end"):
        edit_span(metrics_run, first, **{change: 99.5})
    elif change == "class":
        edit_span(metrics_run, first, **{"class": "minor"})
    elif change == "tags":
        edit_span(metrics_run, first, tags=["domain_term"])
    elif change == "context":
        edit_span(metrics_run, first, context={})
    elif change == "added":
        add_span(metrics_run, span_rec(rid, 8, 0, 70.0, "minor"))
    else:
        drop_span(metrics_run, first)
    _refused_unchanged(metrics_run, rid, path, "spans changed")
    out = cli(metrics_run)
    assert out.exit_code == 2 and KEY_INVALID in out.output and SENTINEL not in out.output
    assert rid in generate(metrics_run, force=True).written
    stored = json.loads((metrics_run.dir / "key.json").read_text(encoding="utf-8"))["inputs"][rid]
    assert not review.input_problems(stored, [r for r in _spans(metrics_run) if r["recording_id"] == rid])


def _spans(run: Run) -> list[dict[str, Any]]:
    lines = (run.dir / evaluate.SPANS_FILE).read_text(encoding="utf-8").splitlines()
    return [r for r in map(json.loads, lines) if r["class"] in ("material", "minor")]


def test_a_change_outside_the_rendered_fields_keeps_the_graded_file(metrics_run: Run) -> None:
    rid, path = _graded_layout(metrics_run)
    edit_span(metrics_run, f"{rid}:3:0", norm={BASE: "other"}, columns=[1, 2])
    key_before = (metrics_run.dir / "key.json").read_bytes()
    assert rid in generate(metrics_run).skipped
    assert (metrics_run.dir / "key.json").read_bytes() == key_before


def test_a_changed_span_of_an_ungraded_file_is_rewritten(metrics_run: Run) -> None:
    rid = layout_run(metrics_run)
    generate(metrics_run)
    edit_span(metrics_run, f"{rid}:3:0", start=30.25)
    assert rid in generate(metrics_run).written
    assert "00:30.2" in review_path(metrics_run, rid).read_text(encoding="utf-8")


@pytest.mark.parametrize("legacy", ["schema_1", "recording_without_inputs"])
def test_legacy_key_is_kept_unchecked_and_not_adopted(metrics_run: Run, legacy: str) -> None:
    rid, path = _graded_layout(metrics_run)

    def make_legacy(doc: dict[str, Any]) -> None:
        if legacy == "schema_1":
            doc["schema_version"] = 1
            del doc["inputs"]
        else:
            del doc["inputs"][rid]

    edit_key(metrics_run, make_legacy)
    mapping = json.loads((metrics_run.dir / "key.json").read_text(encoding="utf-8"))["recordings"][rid]
    edit_span(metrics_run, f"{rid}:3:0", start=30.25)  # unchecked: a legacy key has nothing to compare
    file_before = path.read_bytes()
    result = generate(metrics_run)
    assert rid in result.skipped and path.read_bytes() == file_before
    key = json.loads((metrics_run.dir / "key.json").read_text(encoding="utf-8"))
    assert key["schema_version"] == 2 and key["recordings"][rid] == mapping
    assert rid not in key["inputs"] and set(key["inputs"]) == set(metrics_run.ids) - {rid}  # the rest are written


def damage_inputs(doc: dict[str, Any], rid: str, damage: str) -> None:
    """One malformed `key.json` shape (`test-planning` lens 11), for the recording `rid` and its span `<rid>:3:0`."""
    span = f"{rid}:3:0"
    inputs: dict[str, Any] = doc.get("inputs") or {}
    match damage:
        case "inputs_missing":
            del doc["inputs"]
        case "inputs_null":
            doc["inputs"] = None
        case "inputs_list":
            doc["inputs"] = [rid]
        case "version_bool" | "version_3" | "version_string" | "version_null":
            doc["schema_version"] = {"version_bool": True, "version_3": 3, "version_string": "2"}.get(damage)
        case "entry_string":
            inputs[rid] = "abc"
        case "entry_null":
            inputs[rid] = None
        case "fingerprint_short" | "fingerprint_upper" | "fingerprint_null" | "fingerprint_number":
            inputs[rid][span] = {
                "fingerprint_short": "0" * 63,
                "fingerprint_upper": inputs[rid][span].upper(),
                "fingerprint_null": None,
                "fingerprint_number": 7,
            }[damage]
        case "fingerprint_other":
            inputs[rid][span] = "0" * 64
        case "unknown_span":
            inputs[rid][f"{rid}:7:7"] = "0" * 64
        case "missing_span":
            del inputs[rid][span]
        case _:
            raise AssertionError(damage)


DAMAGES = {
    "inputs_missing": "fingerprints in key.json are unusable",
    "inputs_null": "fingerprints in key.json are unusable",
    "inputs_list": "fingerprints in key.json are unusable",
    "version_bool": "schema_version this version does not read",
    "version_3": "schema_version this version does not read",
    "version_string": "schema_version this version does not read",
    "version_null": "schema_version this version does not read",
    "entry_string": "fingerprints in key.json are unusable",
    "entry_null": "fingerprints in key.json are unusable",
    "fingerprint_short": "fingerprints in key.json are unusable",
    "fingerprint_upper": "fingerprints in key.json are unusable",
    "fingerprint_null": "fingerprints in key.json are unusable",
    "fingerprint_number": "fingerprints in key.json are unusable",
    "fingerprint_other": "spans changed",
    "unknown_span": "spans changed",
    "missing_span": "spans changed",
}


@pytest.mark.parametrize(("damage", "words"), DAMAGES.items(), ids=list(DAMAGES))
def test_unusable_stored_inputs_refuse_a_graded_file(metrics_run: Run, damage: str, words: str) -> None:
    """Lens 11 for the `inputs` reader of `review-files`: each malformed shape refuses a skipped file, writing nothing;
    `--force` regenerates."""
    rid, path = _graded_layout(metrics_run)
    edit_key(metrics_run, lambda doc: damage_inputs(doc, rid, damage))
    _refused_unchanged(metrics_run, rid, path, words)
    assert rid in generate(metrics_run, force=True).written


def test_unusable_inputs_without_a_graded_file_are_replaced(metrics_run: Run) -> None:
    layout_run(metrics_run)
    generate(metrics_run)
    edit_key(metrics_run, lambda doc: doc.update(inputs=None))
    result = generate(metrics_run)
    assert not result.skipped
    key = json.loads((metrics_run.dir / "key.json").read_text(encoding="utf-8"))
    assert set(key["inputs"]) == set(metrics_run.ids)


def test_key_recordings_not_an_object_refuse_a_graded_file(metrics_run: Run) -> None:
    rid, path = _graded_layout(metrics_run)
    edit_key(metrics_run, lambda doc: doc.update(recordings=[rid]))
    _refused_unchanged(metrics_run, rid, path, "no usable entry")


@pytest.mark.parametrize("ch", sorted(review.RESERVED_NAME_CHARS) + ["\n", "\x00", "\x7f"])
def test_clip_name_replaces_reserved_and_control_characters(ch: str) -> None:
    # Generated names stay openable in editors, shells and on every OS (process retro round 6 F1).
    name = review.clip_name(f"rec{ch}id:3:1")
    assert name == "rec_id_3_1.wav"
    assert not set(name) & review.RESERVED_NAME_CHARS


def test_clip_name_keeps_ordinary_ids() -> None:
    rid = "0193a2b4-5c6d-7e8f-9a0b-1c2d3e4f5a6b"
    assert review.clip_name(f"{rid}:12:0") == f"{rid}_12_0.wav"


# ---- Spans and review files that hold a character `str.splitlines()` would split on


@pytest.mark.parametrize("char", LINE_CHARS, ids=LINE_CHAR_IDS)
def test_review_files_reads_a_span_whose_text_holds_a_line_separator(metrics_run: Run, char: str) -> None:
    run = metrics_run
    rid = run.ids[0]
    record = span_rec(rid, 0, 0, 1.0, "material", f"{SENTINEL}{char}{SENTINEL}")
    write_real_spans(run.dir / evaluate.SPANS_FILE, [record, span_rec(rid, 1, 0, 5.0, "minor")])
    generate(run)
    text = review_path(run, rid).read_text(encoding="utf-8")
    assert [ln for ln in text.split("\n") if char in ln] == []
    assert f"{SENTINEL} {SENTINEL}" in text
    assert [i.span_id for i in review.parse_review_file(review_path(run, rid)).items] == [f"{rid}:0:0", f"{rid}:1:0"]


@pytest.mark.parametrize("char", LINE_CHARS, ids=LINE_CHAR_IDS)
def test_a_none_answer_holding_a_line_separator_is_parsed_whole_and_clips_keep_it(metrics_run: Run, char: str) -> None:
    path = one_span_file(metrics_run, "material")
    text = path.read_text(encoding="utf-8").replace("**Answer:**\n", f"**Answer:** none: a{char}b\n", 1)
    path.write_text(text, encoding="utf-8")
    parsed = review.parse_review_file(path)
    assert parsed.items[0].answer == Answer("none", text=f"a{char}b")
    assert review.has_entries(path)
    link = {f"{metrics_run.ids[0]}:4:1": "[clip](x)"}
    assert review.set_clips(text, metrics_run.ids[0], link) == text.replace("**Clip:**\n", "**Clip:** [clip](x)\n", 1)
