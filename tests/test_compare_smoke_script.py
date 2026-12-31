# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static checks of deploy/compare-smoke.sh (task 3.7): it refuses the live project and bad input before
starting anything."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "deploy" / "compare-smoke.sh"
BASH = shutil.which("bash")


def _run(**env: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run(  # noqa: S603 -- fixed script path, no user input
        [BASH, str(SCRIPT)], env={**os.environ, **env}, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.parametrize("project", ["voiceintake", "voiceintake_x"])
def test_refuses_the_live_project(project: str) -> None:
    proc = _run(COMPARE_SMOKE_PROJECT=project)
    assert proc.returncode == 2
    assert "live stack" in proc.stderr


@pytest.mark.parametrize("project", ["Bad Name", "-x", "a/b"])
def test_refuses_a_bad_project_name(project: str) -> None:
    proc = _run(COMPARE_SMOKE_PROJECT=project)
    assert proc.returncode == 2
    assert "must match" in proc.stderr


def test_refuses_a_bad_port_offset_and_timeout() -> None:
    assert "port offset" in _run(COMPARE_SMOKE_PORT_OFFSET="1e4").stderr
    assert "COMPARE_SMOKE_TIMEOUT" in _run(COMPARE_SMOKE_TIMEOUT="soon").stderr


def test_refuses_a_seed_that_is_not_a_directory(tmp_path: Path) -> None:
    proc = _run(COMPARE_SEED=str(tmp_path / "missing"))
    assert proc.returncode == 2
    assert "not a directory" in proc.stderr


def test_defaults_use_its_own_project_and_offset_and_one_model() -> None:
    text = SCRIPT.read_text()
    assert "voiceintake-csmoke" in text
    assert "14000" in text
    assert 'MODEL="parakeet-tdt-0.6b-v3-fp32"' in text
    assert "HF_HUB_OFFLINE=1" in text
