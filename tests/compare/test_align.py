# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pivot alignment (design D7; spec "Multi-hypothesis alignment")."""

import json

from voiceintake.compare.align import Column, align_segment, column_agrees
from voiceintake.compare.normalize import NormToken


def toks(text: str) -> list[NormToken]:
    return [NormToken(w, i) for i, w in enumerate(text.split())]


def grid(columns: list[Column]) -> list[tuple[int | None, int | None, dict[str, str | None]]]:
    return [
        (c.baseline_index, c.insertion_rank, {k: (v.norm if v else None) for k, v in c.cells.items()}) for c in columns
    ]


def run(baseline: str, **cands: str) -> list[Column]:
    tokens = {"base": toks(baseline)} | {k: toks(v) for k, v in cands.items()}
    return align_segment(tokens, "base")


def test_identical_is_all_baseline_columns_and_agrees() -> None:
    cols = run("push the branch", a="push the branch")
    assert [c.baseline_index for c in cols] == [0, 1, 2]
    assert all(column_agrees(c) for c in cols)


def test_deletion_gives_gap() -> None:
    cols = grid(run("push the branch", a="push branch"))
    assert cols[1] == (1, None, {"base": "the", "a": None})
    assert len(cols) == 3


def test_one_inserter() -> None:
    cols = grid(run("push the branch", a="push the new branch"))
    assert cols[2] == (None, 0, {"base": None, "a": "new"})
    assert cols[3][0] == 2 and len(cols) == 4


def test_two_inserters_share_a_column() -> None:
    cols = grid(run("push the branch", a="push the new branch", b="push the old branch"))
    assert cols[2] == (None, 0, {"base": None, "a": "new", "b": "old"})
    assert len(cols) == 4


def test_k_th_inserted_word_rule() -> None:
    cols = grid(run("push branch", a="push very new branch", b="push old branch"))
    assert cols[1] == (None, 0, {"base": None, "a": "very", "b": "old"})
    assert cols[2] == (None, 1, {"base": None, "a": "new", "b": None})
    assert cols[3][0] == 1


def test_insertion_before_first_and_after_last() -> None:
    cols = grid(run("push", a="so push now"))
    assert [(c[0], c[1]) for c in cols] == [(None, 0), (0, None), (None, 0)]


def test_substitution() -> None:
    cols = grid(run("push the branch", a="push a branch"))
    assert cols[1] == (1, None, {"base": "the", "a": "a"})
    assert not column_agrees(run("push the branch", a="push a branch")[1])


def test_replace_with_unequal_tail() -> None:
    cols = grid(run("a b c d", a="a x y z d"))
    flat = [c[2]["a"] for c in cols]
    assert flat[0] == "a" and flat[-1] == "d"
    assert {"x", "y", "z"} <= set(flat)
    assert not any(all(v is None for v in c[2].values()) for c in cols)


def test_empty_baseline_makes_every_token_an_insertion() -> None:
    cols = grid(run("", a="one two"))
    assert cols == [
        (None, 0, {"base": None, "a": "one"}),
        (None, 1, {"base": None, "a": "two"}),
    ]


def test_empty_candidate_is_all_gaps() -> None:
    cols = grid(run("one two", a=""))
    assert cols == [(0, None, {"base": "one", "a": None}), (1, None, {"base": "two", "a": None})]


def test_all_empty_gives_no_columns() -> None:
    assert run("", a="") == []


def test_model_order_follows_input() -> None:
    cols = align_segment({"z": toks("a"), "base": toks("a"), "m": toks("a")}, "base")
    assert list(cols[0].cells) == ["z", "base", "m"]


def test_column_agrees_counts_gap_as_value() -> None:
    cols = run("push the branch", a="push branch")
    assert not column_agrees(cols[1])


def test_deterministic_json() -> None:
    def dump() -> bytes:
        cols = run("a b c d", x="a c d e", y="b b c", z="")
        return json.dumps(grid(cols), sort_keys=True).encode()

    assert dump() == dump()
