# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pivot alignment of every model's tokens to the baseline (design D7; spec "Multi-hypothesis alignment").

Each candidate is aligned to the baseline with Levenshtein opcodes over the normalized tokens. The alignments merge
into one column sequence: each baseline token is a column, and the words candidates insert between the same two
baseline tokens share insertion columns in order (the k-th inserted word of each candidate goes in the k-th insertion
column). `rapidfuzz` is imported only inside `_opcodes`, through `importlib`.
"""

import importlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from voiceintake.compare.normalize import NormToken


@dataclass(frozen=True)
class Column:
    """One alignment column. `cells` has every model key (None is a gap).

    A baseline column has `baseline_index` set and no `insertion_rank`; an insertion column has `insertion_rank` k
    (0-based) and no `baseline_index`.
    """

    cells: Mapping[str, NormToken | None]
    baseline_index: int | None
    insertion_rank: int | None


def column_agrees(column: Column) -> bool:
    """True when every cell has the same normalized text (a gap counts as a value of its own)."""
    values = {None if cell is None else cell.norm for cell in column.cells.values()}
    return len(values) == 1


def _opcodes(a: list[str], b: list[str]) -> list[Any]:
    module: Any = importlib.import_module("rapidfuzz.distance")
    return list(module.Levenshtein.opcodes(a, b))


def _align_one(
    baseline: Sequence[NormToken], candidate: Sequence[NormToken]
) -> tuple[list[NormToken | None], dict[int, list[NormToken]]]:
    """Per-baseline-index cell for one candidate, and its insertions keyed by the baseline index they come before."""
    cells: list[NormToken | None] = [None] * len(baseline)
    inserts: dict[int, list[NormToken]] = {}
    ops = _opcodes([t.norm for t in baseline], [t.norm for t in candidate])
    for op in ops:
        src_len = op.src_end - op.src_start
        dest_len = op.dest_end - op.dest_start
        paired = min(src_len, dest_len) if op.tag in ("equal", "replace") else 0
        for k in range(paired):
            cells[op.src_start + k] = candidate[op.dest_start + k]
        extra = candidate[op.dest_start + paired : op.dest_end]
        if extra:
            inserts.setdefault(op.src_start + paired, []).extend(extra)
    return cells, inserts


def align_segment(tokens: Mapping[str, Sequence[NormToken]], baseline_key: str) -> list[Column]:
    """Merge every model's alignment to the baseline into one column sequence."""
    keys = list(tokens)
    baseline = tokens[baseline_key]
    n = len(baseline)
    aligned = {k: _align_one(baseline, tokens[k]) for k in keys if k != baseline_key}

    columns: list[Column] = []
    for pos in range(n + 1):
        depth = max((len(ins.get(pos, ())) for _, ins in aligned.values()), default=0)
        for rank in range(depth):
            cells: dict[str, NormToken | None] = {}
            for key in keys:
                got = aligned[key][1].get(pos, []) if key != baseline_key else []
                cells[key] = got[rank] if rank < len(got) else None
            columns.append(Column(MappingProxyType(cells), None, rank))
        if pos < n:
            cells = {key: baseline[pos] if key == baseline_key else aligned[key][0][pos] for key in keys}
            columns.append(Column(MappingProxyType(cells), pos, None))
    return columns
