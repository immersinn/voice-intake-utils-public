# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `compare` extra pins the libraries that produce transcripts exactly (design D4, row 30)."""

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
PINS = {
    "torch": "2.11.0",
    "torchaudio": "2.11.1",
    "transformers": "5.25.0",
    "accelerate": "1.16.0",
    "faster-whisper": "1.2.1",
    "ctranslate2": "4.9.1",
    "tokenizers": "0.23.3",
}


@pytest.fixture(scope="module")
def pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def extra(pyproject: dict) -> dict[str, Requirement]:
    reqs = [Requirement(r) for r in pyproject["project"]["optional-dependencies"]["compare"]]
    return {r.name: r for r in reqs}


@pytest.mark.parametrize(("name", "version"), PINS.items())
def test_library_pinned_exactly(extra: dict[str, Requirement], name: str, version: str) -> None:
    specs = list(extra[name].specifier)
    assert [(s.operator, s.version) for s in specs] == [("==", version)]


def test_non_output_libraries_keep_lower_bounds(extra: dict[str, Requirement]) -> None:
    for name in ("rapidfuzz", "huggingface-hub"):
        assert [s.operator for s in extra[name].specifier] == [">="]


def test_torch_index_is_explicit_and_scoped_to_the_extra(pyproject: dict) -> None:
    uv = pyproject["tool"]["uv"]
    indexes = uv["index"]
    assert len(indexes) == 1
    assert indexes[0]["explicit"] is True
    assert indexes[0]["url"] == "https://download.pytorch.org/whl/cpu"
    sources = uv["sources"]
    assert set(sources) == {"torch", "torchaudio"}
    for source in sources.values():
        assert source == {"index": indexes[0]["name"], "extra": "compare"}


def test_production_dependencies_do_not_name_the_extra(pyproject: dict) -> None:
    runtime = {Requirement(r).name for r in pyproject["project"]["dependencies"]}
    assert runtime.isdisjoint(PINS)
