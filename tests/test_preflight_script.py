# SPDX-License-Identifier: AGPL-3.0-or-later
"""The project-setup preflight judges the Node version against ui/package.json's engines range (>=22.12)."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".claude/skills/project-setup/scripts/preflight.sh"


def node_line(tmp_path: Path, version: str) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    node = bin_dir / "node"
    node.write_text(f"#!/bin/sh\necho {version}\n")
    node.chmod(0o755)
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)},
    ).stdout
    return next(line for line in out.splitlines() if " node " in f" {line} ")


@pytest.mark.parametrize("version", ["v22.12.0", "v22.20.1", "v24.1.0", "v26.0.0"])
def test_supported_node_is_ok(tmp_path: Path, version: str):
    assert node_line(tmp_path, version).startswith("ok ")


@pytest.mark.parametrize("version", ["v18.19.0", "v22.11.0", "v20.18.0"])
def test_node_below_the_engines_range_is_flagged(tmp_path: Path, version: str):
    line = node_line(tmp_path, version)
    assert line.startswith("!! ")
    assert "too old" in line


def test_unrecognised_node_version_is_flagged(tmp_path: Path):
    assert "unrecognised version" in node_line(tmp_path, "nightly")
