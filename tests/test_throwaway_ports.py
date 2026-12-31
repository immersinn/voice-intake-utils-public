# SPDX-License-Identifier: AGPL-3.0-or-later
"""Throwaway stacks publish every host port below the kernel's ephemeral range, where an outgoing connection could take
the port first (CI e2e, 2026-11-23: the walkthrough's 38080 was already in use), and their ports never overlap."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/throwaway-stack.sh"
# The default offsets of the scripts that start a throwaway stack (the throwaway-stack.sh default is 10000).
DEFAULTS = {
    "deploy/compose-smoke.sh": r'VI_STACK_PORT_OFFSET="\$\{VI_STACK_PORT_OFFSET:-(\d+)\}"',
    "deploy/walkthrough.sh": r'OFFSET="\$\{WALKTHROUGH_PORT_OFFSET:-(\d+)\}"',
    "deploy/fresh-run.sh": r'OFFSET="\$\{FRESH_PORT_OFFSET:-(\d+)\}"',
}


def ephemeral_low() -> int:
    try:
        return int(Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split()[0])
    except OSError, ValueError, IndexError:
        return 32768


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(SCRIPT), "-p", "voiceintake-porttest", *args], capture_output=True, text=True
    )


def published(offset: int) -> set[int]:
    result = run("-o", str(offset), "ports")
    assert result.returncode == 0, result.stderr
    return {int(line.rsplit(":", 1)[1]) for line in result.stdout.splitlines()}


def default_offsets() -> dict[str, int]:
    found = {"deploy/throwaway-stack.sh": 10000}
    for path, pattern in DEFAULTS.items():
        match = re.search(pattern, (ROOT / path).read_text())
        assert match, f"no default offset in {path}"
        found[path] = int(match.group(1))
    return found


def test_every_default_offset_stays_below_the_ephemeral_range():
    for path, offset in default_offsets().items():
        ports = published(offset)
        assert len(ports) == 6, path
        assert max(ports) < ephemeral_low(), (path, offset)


def test_stacks_never_share_a_port_with_each_other_or_the_live_stack():
    live = {5432, 8000, 8080, 4318, 13133, 16686}
    seen = set(live)
    for path, offset in default_offsets().items():
        ports = published(offset)
        assert not ports & seen, path
        seen |= ports


@pytest.mark.parametrize("command", ["ports", "up"])
def test_an_offset_reaching_the_ephemeral_range_is_refused_before_anything_starts(command: str):
    offset = ephemeral_low() - 16686  # Jaeger's 16686 lands exactly on the first ephemeral port
    result = run("-o", str(offset), command)
    assert result.returncode == 1
    assert "ephemeral range" in result.stderr
    assert not (ROOT / ".throwaway/voiceintake-porttest").exists()
