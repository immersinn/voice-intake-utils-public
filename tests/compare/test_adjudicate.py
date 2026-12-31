# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare apply-review` (task 5.4): verdicts from answered review files, refusals, and text-free output.

Runs are built in tmp with `test_evaluate.Run`; the review files come from `execute_review_files` and are filled in by
string edits. The sentinel `zebracorn` is used in a `none:` answer: it may reach `verdicts.jsonl` (it stays in
comparisons/) and never stdout or stderr (ADR-0016).
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from voiceintake.cli import app
from voiceintake.compare import adjudicate, evaluate, review
from voiceintake.compare.errors import KEY_INVALID, REVIEW_INVALID, SPANS_MISSING, CompareError

from .test_evaluate import SENTINEL, Run
from .test_review import (
    DAMAGES,
    LINE_CHAR_IDS,
    LINE_CHARS,
    add_span,
    damage_inputs,
    drop_span,
    edit_key,
    edit_span,
    generate,
    review_path,
    span_rec,
    write_real_spans,
    write_spans,
)

runner = CliRunner()
EMPTY_ROW = "|  |  |  |  |  |"
MATERIAL = "**Answer:**\n"


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    made = Run(tmp_path)
    monkeypatch.setattr(adjudicate, "get_settings", lambda: made.settings)
    evaluate.execute_metrics(made.settings, made.run_id)
    return made


def cli(run: Run) -> Result:
    return runner.invoke(app, ["compare", "apply-review", run.run_id])


def key(run: Run) -> dict[str, dict[str, str]]:
    return json.loads((run.dir / "key.json").read_text(encoding="utf-8"))["recordings"]


def verdicts(run: Run) -> list[dict[str, Any]]:
    text = (run.dir / adjudicate.VERDICTS_FILE).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def edit(path: Path, old: str, new: str, count: int = 1) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, count), encoding="utf-8")


def grade_material(path: Path, grade: str = "b", default: str = "(b)", confidence: str = "high") -> None:
    for name, value in (
        ("Agent grade", grade),
        ("Confidence", confidence),
        ("Severity", "meaning"),
        ("Rationale", "because"),
        ("Default", default),
    ):
        edit(path, f"**{name}:**\n", f"**{name}:** {value}\n", count=100)


def grade_minor(path: Path, grade: str = "c, d", default: str = "(c)") -> None:
    edit(path, EMPTY_ROW, f"| {grade} | medium |  | {default} |  |", count=100)


def layout(run: Run) -> tuple[str, str]:
    """rec0: two material spans (the later one first in the file order by time) and a minor; rec1: one minor."""
    r0, r1 = run.ids[0], run.ids[1]
    write_spans(
        run,
        [
            span_rec(r0, 0, 0, 1.0, "material", SENTINEL),
            span_rec(r0, 1, 0, 9.0, "material"),
            span_rec(r0, 0, 1, 4.0, "minor"),
            span_rec(r1, 0, 0, 2.0, "minor"),
            span_rec(r1, 2, 0, 20.0, "filler"),
        ],
    )
    generate(run)
    for rid in (r0, r1):
        grade_material(review_path(run, rid)) if rid == r0 else None
        grade_minor(review_path(run, rid))
    return r0, r1


def untouched(run: Run) -> None:
    assert not (run.dir / adjudicate.VERDICTS_FILE).exists()


def test_blank_uses_default_and_maps_labels_to_models(run: Run) -> None:
    r0, r1 = layout(run)
    out = cli(run)
    assert out.exit_code == 0, out.output
    rows = verdicts(run)
    assert [r["span_id"] for r in rows] == [f"{r0}:0:0", f"{r0}:1:0", f"{r0}:0:1", f"{r1}:0:0"]
    first = rows[0]
    assert first["status"] == "resolved" and first["source"] == "agent_default"
    assert first["correct_labels"] == ["b"] and first["correct_models"] == [key(run)[r0]["b"]]
    assert first["agent_grade"] == [key(run)[r0]["b"]] and first["agent_confidence"] == "high"
    assert first["severity"] == "meaning" and first["class"] == "material" and first["answer"] == ""
    assert first["correct_text"] is None and first["tags"] == [] and first["recording_id"] == r0
    minor = rows[2]
    assert minor["severity"] == "minor" and minor["correct_labels"] == ["c"]
    assert minor["agent_grade"] == [key(run)[r0]["c"], key(run)[r0]["d"]]
    for rid in (r0, r1):
        assert len(set(key(run)[rid].values())) == len(key(run)[rid])
    assert "4 spans, 4 resolved, 0 unresolved, 4 from agent default, 0 from user" in out.output
    assert "without input fingerprints" not in out.output


def test_user_override(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** a, C\n")
    assert cli(run).exit_code == 0
    row = verdicts(run)[0]
    assert row["source"] == "user" and row["correct_labels"] == ["a", "c"]
    assert row["correct_models"] == [key(run)[r0]["a"], key(run)[r0]["c"]] and row["answer"] == "a, c"


def test_default_answer_is_the_users(run: Run) -> None:
    """`default` accepts the agent's default as reviewed: the default's labels, `source: user` (row 67)."""
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** Default\n")
    out = cli(run)
    assert out.exit_code == 0, out.output
    row = verdicts(run)[0]
    assert row["source"] == "user" and row["status"] == "resolved" and row["answer"] == "default"
    assert row["correct_labels"] == ["b"] and row["correct_models"] == [key(run)[r0]["b"]]
    assert "3 from agent default, 1 from user" in out.output


def test_minor_row_answer(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), "| medium |  | (c) |  |", "| medium |  | (c) | f |")
    assert cli(run).exit_code == 0
    row = next(r for r in verdicts(run) if r["class"] == "minor" and r["recording_id"] == r0)
    assert row["source"] == "user" and row["correct_models"] == [key(run)[r0]["f"]]


def test_unparseable_answer_refused(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** maybe b?\n")
    out = cli(run)
    assert out.exit_code == 2
    assert f"{r0}.md" in out.output and f"{r0}:0:0" in out.output and "maybe" not in out.output
    untouched(run)


def test_none_answer_keeps_text_in_file_only(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, f"**Answer:** none: the {SENTINEL} branch\n")
    out = cli(run)
    assert out.exit_code == 0
    row = verdicts(run)[0]
    assert row["correct_labels"] == [] and row["correct_models"] == [] and row["status"] == "resolved"
    assert row["correct_text"] == f"the {SENTINEL} branch" and row["source"] == "user"
    assert row["answer"] == f"none: the {SENTINEL} branch"
    assert SENTINEL not in out.output and SENTINEL not in out.stderr


@pytest.mark.parametrize("char", LINE_CHARS, ids=LINE_CHAR_IDS)
def test_a_line_separator_in_a_span_text_or_a_none_answer_keeps_the_record_whole(run: Run, char: str) -> None:
    rid = run.ids[0]
    text = f"{SENTINEL}{char}{SENTINEL}"
    write_real_spans(
        run.dir / evaluate.SPANS_FILE,
        [span_rec(rid, 0, 0, 1.0, "material", text), span_rec(rid, 1, 0, 9.0, "material", text)],
    )
    generate(run)
    path = review_path(run, rid)
    grade_material(path)
    edit(path, MATERIAL, f"**Answer:** none: a{char}b\n")
    out = cli(run)
    assert out.exit_code == 0, out.output
    rows = [
        json.loads(line)
        for line in (run.dir / adjudicate.VERDICTS_FILE).read_text(encoding="utf-8").split("\n")
        if line
    ]
    assert [r["span_id"] for r in rows] == [f"{rid}:0:0", f"{rid}:1:0"]
    assert rows[0]["correct_text"] == f"a{char}b" and rows[0]["source"] == "user"
    assert SENTINEL not in out.output


def test_none_default_with_blank_answer(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), "**Default:** (b)\n", "**Default:** (none)\n")
    assert cli(run).exit_code == 0
    row = verdicts(run)[0]
    assert row["correct_labels"] == [] and row["correct_models"] == [] and row["correct_text"] is None
    assert row["source"] == "agent_default" and row["status"] == "resolved"


def test_unsure_is_unresolved_and_listed(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** Unsure\n")
    out = cli(run)
    assert out.exit_code == 0
    row = verdicts(run)[0]
    assert row["status"] == "unresolved" and row["source"] == "user" and row["correct_models"] == []
    assert row["correct_labels"] == [] and row["answer"] == "unsure"
    assert f"unsure {r0}:0:0" in out.output and f"vi compare clips {run.run_id}" in out.output
    assert "1 unresolved" in out.output and SENTINEL not in out.output


def test_each_verdict_carries_the_fingerprint_of_its_span(run: Run) -> None:
    layout(run)
    assert cli(run).exit_code == 0

    def read_jsonl(path: Path) -> list[dict[str, Any]]:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]

    spans = {r["id"]: r for r in read_jsonl(run.dir / evaluate.SPANS_FILE)}
    verdicts = read_jsonl(run.dir / adjudicate.VERDICTS_FILE)
    assert verdicts and all(v["span_sha256"] == review.span_fingerprint(spans[v["span_id"]]) for v in verdicts)


def test_no_unsure_no_hint(run: Run) -> None:
    layout(run)
    assert "clips" not in cli(run).output


def test_rerun_replaces_verdicts_atomically(run: Run) -> None:
    layout(run)
    cli(run)
    first = (run.dir / adjudicate.VERDICTS_FILE).read_text(encoding="utf-8")
    assert cli(run).exit_code == 0
    assert (run.dir / adjudicate.VERDICTS_FILE).read_text(encoding="utf-8") == first
    assert not list(run.dir.glob(".verdicts*"))


def test_recording_without_spans_needs_only_its_file(run: Run) -> None:
    layout(run)
    assert review_path(run, run.ids[2]).exists()
    assert cli(run).exit_code == 0
    review_path(run, run.ids[2]).unlink()
    out = cli(run)
    assert out.exit_code == 2 and f"{run.ids[2]}.md" in out.output


def refuse(run: Run, text: str, *, code: str = REVIEW_INVALID) -> Result:
    """Assert a refusal: exit 2, the code and `text` named, no text leaked, an earlier verdicts.jsonl unchanged."""
    verdicts_path = run.dir / adjudicate.VERDICTS_FILE
    verdicts_path.write_text("previous\n", encoding="utf-8")
    out = cli(run)
    assert out.exit_code == 2 and code in out.output and text in out.output, out.output
    assert SENTINEL not in out.output and SENTINEL not in out.stderr
    assert verdicts_path.read_text(encoding="utf-8") == "previous\n"
    assert not list(run.dir.glob(".verdicts*"))
    return out


def test_ungraded_material_refused(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), "**Confidence:** high\n", "**Confidence:**\n")
    refuse(run, f"{r0}.md span {r0}:0:0: ungraded")


def test_ungraded_minor_refused(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), "| c, d | medium |  | (c) |  |", "| c, d | medium |  |  |  |")
    refuse(run, f"{r0}:0:1: ungraded (Default")


def test_missing_file_refused(run: Run) -> None:
    layout(run)
    review_path(run, run.ids[1]).unlink()
    refuse(run, f"{run.ids[1]}.md")


def test_missing_span_refused(run: Run) -> None:
    r0, _ = layout(run)
    path = review_path(run, r0)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(line for line in lines if not line.startswith("| seg ")), encoding="utf-8")
    refuse(run, f"{r0}:0:1: missing from the file")


def test_unknown_span_refused(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), "span 1 · ", "span 7 · ")
    out = refuse(run, f"{r0}:0:7: not a reviewable span")
    assert f"{r0}:0:1: missing from the file" in out.output  # the real span is reported missing too


def test_kind_mismatch_refused(run: Run) -> None:
    r0, _ = layout(run)
    path = review_path(run, r0)
    write_spans(
        run,
        [span_rec(r0, 0, 0, 1.0, "minor"), span_rec(r0, 1, 0, 9.0, "material"), span_rec(r0, 0, 1, 4.0, "minor")],
    )
    refuse(run, f"{r0}:0:0: the file lists it as material")
    assert path.exists()


def test_errors_from_two_files_both_reported(run: Run) -> None:
    r0, r1 = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** maybe b?\n")
    edit(review_path(run, r1), "| c, d | medium |  | (c) |  |", "| c, d | medium |  | (c) | zz |")
    out = refuse(run, f"{r0}.md")
    assert f"{r1}.md" in out.output and f"{r1}:0:0" in out.output


def test_key_missing_refused(run: Run) -> None:
    layout(run)
    (run.dir / "key.json").unlink()
    refuse(run, "key.json", code=KEY_INVALID)


def test_key_unreadable_or_for_another_run(run: Run) -> None:
    layout(run)
    path = run.dir / "key.json"
    good = path.read_text(encoding="utf-8")
    path.write_text("{not json", encoding="utf-8")
    refuse(run, "key.json", code=KEY_INVALID)
    path.write_text(good.replace(run.run_id, "other-run"), encoding="utf-8")
    refuse(run, "another run", code=KEY_INVALID)


def test_key_missing_recording_refused(run: Run) -> None:
    r0, _ = layout(run)
    path = run.dir / "key.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["recordings"][r0]
    path.write_text(json.dumps(doc), encoding="utf-8")
    refuse(run, f"recording {r0} is missing", code=KEY_INVALID)


@pytest.mark.parametrize("damage", ["drop_label", "duplicate_model", "unknown_model"])
def test_key_not_covering_labels_refused(run: Run, damage: str) -> None:
    r0, _ = layout(run)
    path = run.dir / "key.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    mapping = doc["recordings"][r0]
    if damage == "drop_label":
        del mapping["f"]
    elif damage == "duplicate_model":
        mapping["b"] = mapping["a"]
    else:
        mapping["a"] = "no-such-model"
    path.write_text(json.dumps(doc), encoding="utf-8")
    refuse(run, f"recording {r0} does not", code=KEY_INVALID)


@pytest.mark.parametrize("remove", [evaluate.SPANS_FILE, evaluate.METRICS_FILE])
def test_spans_or_metrics_missing_refused(run: Run, remove: str) -> None:
    layout(run)
    (run.dir / remove).unlink()
    with pytest.raises(CompareError) as err:
        adjudicate.execute_apply_review(run.settings, run.run_id)
    assert err.value.code == SPANS_MISSING and err.value.exit_code == 2
    untouched(run)


def test_unknown_run_refused(run: Run) -> None:
    out = runner.invoke(app, ["compare", "apply-review", "no-such-run"])
    assert out.exit_code == 2
    assert review.REVIEW_DIRNAME == "review"


def test_mixed_problems_keep_their_own_codes_and_a_summary_line(run: Run) -> None:
    r0, r1 = layout(run)
    doc = json.loads((run.dir / "key.json").read_text(encoding="utf-8"))
    del doc["recordings"][r0]
    (run.dir / "key.json").write_text(json.dumps(doc), encoding="utf-8")
    edit(review_path(run, r1), "| c, d | medium |  | (c) |  |", "| c, d | medium |  |  |  |")
    out = refuse(run, f"{r1}.md", code=REVIEW_INVALID)
    lines = out.stderr.splitlines() if out.stderr else out.output.splitlines()
    assert lines[0].startswith(f"{REVIEW_INVALID}: 2 problems in 2 files"), lines
    assert any(line.startswith(f"{KEY_INVALID}: key.json: recording {r0}") for line in lines[1:])
    assert any(line.startswith(f"{REVIEW_INVALID}: {r1}.md span") for line in lines[1:])


# ---- Copilot round 1 on PR 28 (row 69)


def test_two_bad_answers_in_one_file_both_reported(run: Run) -> None:
    r0, _ = layout(run)
    edit(review_path(run, r0), MATERIAL, "**Answer:** maybe b?\n", count=2)
    out = refuse(run, f"{r0}:0:0")
    assert f"{r0}:1:0" in out.output and "2 problems in 1 files" in out.output


def test_key_from_before_a_model_was_added_refused(run: Run) -> None:
    layout(run)
    path = run.dir / evaluate.METRICS_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["models"] = [*doc["models"], "added-later"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    refuse(run, "one to one onto the run's models", code=KEY_INVALID)


def test_file_that_lost_a_label_column_refused(run: Run) -> None:
    _, r1 = layout(run)  # rec1 holds only the minor table
    path = review_path(run, r1)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    out = []
    for line in lines:
        if line.startswith("|"):
            bounds = review._cell_bounds(line.rstrip("\n"))
            start, end = bounds[6]  # the `f` column: span, a, b, c, d, e, f, ...
            line = line[: start - 1] + line[end:]
        out.append(line)
    path.write_text("".join(out), encoding="utf-8")
    assert review.parse_review_file(path).labels == ("a", "b", "c", "d", "e")
    refuse(run, f"recording {r1} does not have exactly the labels", code=KEY_INVALID)


def test_metrics_for_another_run_refused_by_apply(run: Run) -> None:
    layout(run)
    path = run.dir / evaluate.METRICS_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["run_id"] = "another-run"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(CompareError) as err:
        adjudicate.execute_apply_review(run.settings, run.run_id)
    assert err.value.code == SPANS_MISSING
    untouched(run)


# ---- Task 6.6: input fingerprints (Copilot round 2 on PR 28; rows 70 and 71)


@pytest.mark.parametrize("change", ["text", "start", "class", "tags", "context", "added", "removed"])
def test_changed_span_refused(run: Run, change: str) -> None:
    r0, _ = layout(run)
    span = f"{r0}:1:0"  # a graded material span
    if change == "text":
        edit_span(run, span, texts={"x": SENTINEL})
    elif change == "start":
        edit_span(run, span, start=8.5)
    elif change == "class":
        edit_span(run, span, **{"class": "minor"})
    elif change == "tags":
        edit_span(run, span, tags=["domain_term"])
    elif change == "context":
        edit_span(run, span, context={})
    elif change == "added":
        span = f"{r0}:5:0"
        add_span(run, span_rec(r0, 5, 0, 30.0, "minor"))
    else:
        drop_span(run, span)
    out = refuse(
        run, f"span {span}", code=KEY_INVALID if change not in ("class", "added", "removed") else REVIEW_INVALID
    )
    assert f"{KEY_INVALID}: key.json: recording {r0}: span {span}" in out.output


def test_every_changed_span_is_named(run: Run) -> None:
    r0, r1 = layout(run)
    edit_span(run, f"{r0}:0:0", end=3.25)
    edit_span(run, f"{r1}:0:0", end=3.25)
    out = refuse(run, f"span {r0}:0:0", code=KEY_INVALID)
    assert f"span {r1}:0:0" in out.output and "2 problems in 2 files" in out.output


@pytest.mark.parametrize("legacy", ["schema_1", "recording_without_inputs"])
def test_legacy_key_applies_unchecked_and_says_so(run: Run, legacy: str) -> None:
    r0, _ = layout(run)

    def make_legacy(doc: dict[str, Any]) -> None:
        if legacy == "schema_1":
            doc["schema_version"] = 1
            del doc["inputs"]
        else:
            del doc["inputs"][r0]

    edit_key(run, make_legacy)
    if legacy == "recording_without_inputs":
        edit_span(run, f"{r0}:1:0", start=8.5)  # unchecked: nothing stored to compare against
    out = cli(run)
    assert out.exit_code == 0, out.output
    count = 3 if legacy == "schema_1" else 1
    assert out.output.splitlines()[0].endswith(f"from user, {count} recordings without input fingerprints")
    assert len(verdicts(run)) == 4


def _verdict_lines(run: Run) -> list[dict[str, Any]]:
    text = (run.dir / adjudicate.VERDICTS_FILE).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.split("\n") if line]


def test_legacy_key_gives_the_same_verdicts_without_a_span_fingerprint(run: Run) -> None:
    """Run 01a20aec's case: a schema-1 key of the same labels gives the same verdicts, but none carries `span_sha256`,
    since nothing compared those spans with what was reviewed (design row 91; code review round 3)."""
    layout(run)
    assert cli(run).exit_code == 0
    before = _verdict_lines(run)
    assert before and all("span_sha256" in v for v in before)
    edit_key(run, lambda doc: (doc.update(schema_version=1), doc.pop("inputs")))
    assert cli(run).exit_code == 0
    after = _verdict_lines(run)
    assert after == [{k: v for k, v in line.items() if k != "span_sha256"} for line in before]


def test_a_recording_without_inputs_gets_no_span_fingerprint(run: Run) -> None:
    r0, r1 = layout(run)
    edit_key(run, lambda doc: doc["inputs"].pop(r1))
    assert cli(run).exit_code == 0
    lines = _verdict_lines(run)
    assert all(("span_sha256" in v) == (v["recording_id"] != r1) for v in lines)
    assert any(v["recording_id"] == r1 for v in lines) and any(v["recording_id"] == r0 for v in lines)


@pytest.mark.parametrize("damage", list(DAMAGES))
def test_unusable_inputs_refused(run: Run, damage: str) -> None:
    """Lens 11 for the `inputs` reader of `apply-review` (the shapes of `test_review.DAMAGES`, span `<r0>:3:0` made
    real here): every one refuses with `key_invalid`, writing nothing."""
    r0, _ = layout(run)
    add_span(run, span_rec(r0, 3, 0, 40.0, "minor"))
    generate(run, force=True)
    grade_material(review_path(run, r0))
    for rid in run.ids[:2]:
        grade_minor(review_path(run, rid))
    assert cli(run).exit_code == 0
    edit_key(run, lambda doc: damage_inputs(doc, r0, damage))
    words = {
        "inputs_missing": "inputs are missing or not an object",
        "inputs_null": "inputs are missing or not an object",
        "inputs_list": "inputs are missing or not an object",
        "entry_string": f"recording {r0}: its input fingerprints are not an object",
        "entry_null": f"recording {r0}: its input fingerprints are not an object",
        "fingerprint_other": f"span {r0}:3:0: changed",
        "unknown_span": f"span {r0}:7:7: fingerprinted but no longer",
        "missing_span": f"span {r0}:3:0: no stored fingerprint",
    }.get(
        damage,
        "schema_version" if damage.startswith("version") else f"span {r0}:3:0: its stored fingerprint is malformed",
    )
    refuse(run, words, code=KEY_INVALID)


def test_unreadable_review_file_refused(run: Run) -> None:
    r0, _ = layout(run)
    review_path(run, r0).write_bytes(b"\xff\xfe not utf-8")
    refuse(run, f"{r0}.md: the file cannot be read")
