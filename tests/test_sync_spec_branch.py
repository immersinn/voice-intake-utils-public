# SPDX-License-Identifier: AGPL-3.0-or-later
"""sync-spec-branch.sh touches spec/<change> only and always restores the protection (retro F6)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/github/sync-spec-branch.sh"
SHA = "ab" * 20

# fake gh: records every call in ./calls; ./fail-<n> makes calls whose text contains the file's content fail
FAKE_GH = r"""#!/bin/bash
d=$(dirname "$0")
echo "gh $*" >>"$d/calls"
if [ -e "$d/fail" ] && [[ "$*" == *"$(cat "$d/fail")"* ]]; then echo "boom" >&2; exit 1; fi
case "$*" in
  *"git/ref/heads/"*) cat "$d/ref-sha" ;;
  *"commits/"*) echo "$2" | sed 's|.*/||' ;;
  *) echo '{}' ;;
esac
"""

FAKE_PROTECT = """#!/bin/bash
echo "protect $*" >>"$(dirname "$0")/calls"
[ ! -e "$(dirname "$0")/protect-fails" ]
"""


class Setup:
    def __init__(self, tmp_path: Path):
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in (("gh", FAKE_GH), ("protect", FAKE_PROTECT)):
            f = self.bin / name
            f.write_text(body)
            f.chmod(0o755)
        (self.bin / "ref-sha").write_text(SHA)
        self.calls_file = self.bin / "calls"

    def run(self, *args: str, test_mode: bool = True) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.bin),
            "SYNC_PROTECT_SCRIPT": str(self.bin / "protect"),
        }
        if test_mode:
            env["SYNC_TEST_MODE"] = "1"
        return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


@pytest.mark.parametrize("change", ["main", "../main", "spec/x", "a b", "", "-x"])
def test_non_spec_names_are_refused_before_any_call(setup: Setup, change: str):
    out = setup.run("o/r", change, SHA)
    assert out.returncode == 2
    assert setup.calls() == []


def test_delete_refuses_non_spec_names_too(setup: Setup):
    out = setup.run("--delete", "o/r", "../main")
    assert out.returncode == 2
    assert setup.calls() == []


@pytest.mark.parametrize("bad", ["abc", "g" * 40, "A" * 40, "a" * 41, "HEAD"])
def test_bad_sha_is_refused(setup: Setup, bad: str):
    out = setup.run("o/r", "chg", bad)
    assert out.returncode == 2
    assert setup.calls() == []


def test_sha_missing_on_github_is_refused_without_changes(setup: Setup):
    (setup.bin / "fail").write_text("commits/")
    out = setup.run("o/r", "chg", SHA)
    assert out.returncode == 1
    assert not any("DELETE" in c or "PATCH" in c for c in setup.calls())
    assert not any(c.startswith("protect") for c in setup.calls())


def test_wrong_argument_count_is_a_usage_error(setup: Setup):
    assert setup.run("o/r", "chg").returncode == 2
    assert setup.run("--delete", "o/r").returncode == 2


def test_happy_path_order(setup: Setup):
    out = setup.run("o/r", "chg", SHA)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == f"sync-spec-branch: spec/chg at {SHA[:7]}, protection restored"
    calls = setup.calls()
    steps = [
        f"gh api repos/o/r/commits/{SHA}",
        "gh api -X DELETE repos/o/r/branches/spec%2Fchg/protection",
        f"gh api -X PATCH repos/o/r/git/refs/heads/spec/chg -f sha={SHA} -F force=true",
        "protect o/r spec/chg",
        "gh api repos/o/r/git/ref/heads/spec/chg",
        "gh api repos/o/r/branches/spec%2Fchg/protection",
    ]
    idx = [next(i for i, c in enumerate(calls) if c.startswith(s)) for s in steps]
    assert idx == sorted(idx)
    assert sum(c.startswith("protect") for c in calls) == 1


def test_ref_move_failure_still_restores_protection(setup: Setup):
    (setup.bin / "fail").write_text("-X PATCH")
    out = setup.run("o/r", "chg", SHA)
    assert out.returncode != 0
    assert "FAILED" in out.stderr
    calls = setup.calls()
    assert calls[-1] == "protect o/r spec/chg"
    assert any("-X DELETE repos/o/r/branches/spec%2Fchg/protection" in c for c in calls)


def test_ref_at_wrong_sha_fails_the_check(setup: Setup):
    (setup.bin / "ref-sha").write_text("c" * 40)
    out = setup.run("o/r", "chg", SHA)
    assert out.returncode == 1
    assert "expected" in out.stderr
    assert "protection restored" not in out.stdout


def test_failed_restore_is_reported_with_the_command_to_run(setup: Setup):
    (setup.bin / "protect-fails").write_text("")
    out = setup.run("o/r", "chg", SHA)
    assert out.returncode != 0
    assert "run " in out.stderr
    assert "protection restored" not in out.stdout


def test_delete_happy_path(setup: Setup):
    out = setup.run("--delete", "o/r", "chg")
    assert out.returncode == 0, out.stderr
    assert "spec/chg deleted" in out.stdout
    assert setup.calls() == [
        "gh api -X DELETE repos/o/r/branches/spec%2Fchg/protection",
        "gh api -X DELETE repos/o/r/git/refs/heads/spec/chg",
    ]


def test_delete_failure_restores_protection(setup: Setup):
    (setup.bin / "fail").write_text("git/refs/heads")
    out = setup.run("--delete", "o/r", "chg")
    assert out.returncode != 0
    assert setup.calls()[-1] == "protect o/r spec/chg"


def test_protect_override_is_ignored_outside_test_mode(setup: Setup):
    # code review of PR 26: a SYNC_PROTECT_SCRIPT left exported must never replace the real protect-main.sh
    setup.run("o/r", "x", SHA, test_mode=False)
    assert not any(c.startswith("protect ") for c in setup.calls())
