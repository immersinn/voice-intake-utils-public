# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run manifest file: atomic writes and the resume checks (task 3.6, design D6)."""

import json
from pathlib import Path
from typing import Any

import pytest

from voiceintake.compare import manifest as mf


def test_write_is_atomic_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "run.json"
    mf.write_json_atomic(target, {"a": 1})
    mf.write_json_atomic(target, {"a": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["run.json"]


def test_a_failed_write_keeps_the_old_file_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "run.json"
    mf.write_json_atomic(target, {"a": 1})
    with pytest.raises(TypeError):
        mf.write_json_atomic(target, {"a": object()})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["run.json"]


def test_read_manifest(tmp_path: Path) -> None:
    path = tmp_path / "run.json"
    assert mf.read_manifest(path) is None
    path.write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError, match="not a JSON object"):
        mf.read_manifest(path)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Expecting"):
        mf.read_manifest(path)
    mf.write_json_atomic(path, {"k": 1})
    assert mf.read_manifest(path) == {"k": 1}


def test_has_pair_statuses() -> None:
    assert not mf.has_pair_statuses({})
    assert not mf.has_pair_statuses({"pairs": {}})
    assert not mf.has_pair_statuses({"pairs": {"m": {}}})
    assert mf.has_pair_statuses({"pairs": {"m": {"r": mf.new_pair()}}})


def _record(**over: Any) -> dict[str, Any]:
    return {"key": "m", "revision": "r1", "decoding": {"beam": 5}, "library_versions": {"lib": "1"}, **over}


@pytest.mark.parametrize(
    "field_over", [{"revision": "r2"}, {"decoding": {"beam": 1}}, {"library_versions": {"lib": "2"}}]
)
def test_changed_models_flags_each_compared_field(field_over: dict[str, Any]) -> None:
    assert mf.changed_models({"models": [_record()]}, [_record(**field_over)]) == ["m"]


def test_changed_models_ignores_identical_and_new_models() -> None:
    assert mf.changed_models({"models": [_record()]}, [_record(), _record(key="new", revision="x")]) == []


def test_jsonl_lines_split_on_newline_only_and_drop_the_final_empty_item() -> None:
    assert mf.jsonl_lines("") == []
    assert mf.jsonl_lines("a\n") == ["a"] and mf.jsonl_lines("a") == ["a"]
    assert mf.jsonl_lines('a b\x0c\n"c"\n') == ["a b\x0c", '"c"']
    assert mf.jsonl_lines("a\n\nb\n") == ["a", "", "b"]  # a blank line stays visible, so a reader can refuse it


def test_text_lines_keep_their_newlines_and_split_on_newline_only() -> None:
    assert mf.text_lines("") == []
    assert mf.text_lines("a\nb") == ["a\n", "b"] and mf.text_lines("a\r\nb\n") == ["a\r\n", "b\n"]
    assert mf.text_lines("a b\n\n") == ["a b\n", "\n"]
    assert "".join(mf.text_lines("x \ny\x1c")) == "x \ny\x1c"


def test_text_lines_also_split_after_a_lone_carriage_return_keeping_the_ending() -> None:
    assert mf.text_lines("a\rb\r") == ["a\r", "b\r"]
    assert mf.text_lines("a\rb\r\nc\nd") == ["a\r", "b\r\n", "c\n", "d"]
    for sep in (" ", " ", "\x85", "\x0b", "\x0c"):
        assert mf.text_lines(f"x{sep}y\r") == [f"x{sep}y\r"]
