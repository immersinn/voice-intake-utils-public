# SPDX-License-Identifier: AGPL-3.0-or-later
"""pr-ci.sh dispatches ci.yml and security.yml on the PR head branch; refuses an unready PR."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/gh/pr-ci.sh"

FAKE_GH = r"""#!/bin/bash
# fake gh: serves the PR from files next to it and records every `workflow run` call
d=$(dirname "$0")/state
case "$1 $2" in
  "repo view") echo "o/r" ;;
  "pr view")
    case "$*" in
      *headRefOid*)
        jq -n --arg h "$(cat "$d/head")" --arg s "$(cat "$d/state_name")" '{number: 7, url: "u",
          state: $s, isDraft: true, baseRefName: "main", headRefName: "feature", headRefOid: $h, statusCheckRollup: []}'
        ;;
      *) echo 7 ;;
    esac
    ;;
  "workflow run") echo "$*" >>"$d/dispatched" ;;
  "api "*)
    case "$*" in
      *actions/runs\?*) echo '{"workflow_runs": []}' ;;
      *check-runs*) echo '{"check_runs": []}' ;;
      *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
    esac
    ;;
  "run list")
    case "$*" in
      *--workflow*)
        # per-workflow listing: an old run (another sha) always; the dispatched run once `workflow run` ran for it
        wf=$(sed -n 's/.*--workflow \([^ ]*\).*/\1/p' <<<"$*")
        [ ! -e "$d/list-fail" ] || exit 1
        n=$(grep -c "$wf" "$d/dispatched" 2>/dev/null || true)
        jq -n --arg wf "$wf" --arg h "$(cat "$d/head")" --arg dispatched "$n" \
          --arg nourl "$([ -e "$d/no-urls" ] && echo 1)" '
          [{databaseId: 1, url: "https://x/runs/old-\($wf)", createdAt: "2026-01-01T00:00:00Z", headSha: ("0" * 40)}]
          + (if $dispatched != "" and $dispatched != "0" and $nourl == ""
             then [{databaseId: (if $wf == "ci.yml" then 100 else 200 end), url: "https://x/runs/\($wf)",
                    createdAt: "2026-01-02T00:00:00Z", headSha: $h}] else [] end)'
        ;;
      *) if [ -e "$d/no-runs" ]; then echo 0; else wc -l <"$d/dispatched" 2>/dev/null || echo 0; fi ;;
    esac ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 -- fixed argv, git in a throwaway repository
        ["/usr/bin/git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class Setup:
    def __init__(self, tmp_path: Path):
        self.work = tmp_path / "work"
        git(tmp_path, "init", "-b", "feature", str(self.work))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.work, "config", k, v)
        (self.work / "f").write_text("x")
        git(self.work, "add", "f")
        git(self.work, "commit", "-m", "one")
        self.head = git(self.work, "rev-parse", "HEAD")
        self.bin = tmp_path / "bin"
        self.state = self.bin / "state"
        self.state.mkdir(parents=True)
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        (self.state / "head").write_text(self.head)
        (self.state / "state_name").write_text("OPEN")

    def dispatched(self) -> list[str]:
        f = self.state / "dispatched"
        return f.read_text().splitlines() if f.exists() else []

    def run(self, *args: str, tries: str = "24") -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.bin),
            "GH_RETRY_DELAYS": "0 0",
            "PRCI_WAIT_TRIES": tries,
            "PRCI_URL_TRIES": "2",
            "PRCI_URL_DELAY": "0",
        }
        return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(SCRIPT), "7", *args],
            cwd=self.work,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_dispatches_both_workflows_light(setup: Setup):
    out = setup.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert setup.dispatched() == ["workflow run ci.yml --ref feature", "workflow run security.yml --ref feature"]
    assert f"deploy/gh/pr-watch.sh 7 --head {setup.head[:7]}" in out.stdout


def test_full_adds_the_full_input(setup: Setup):
    out = setup.run("--full")
    assert out.returncode == 0, out.stdout + out.stderr
    assert setup.dispatched() == [
        "workflow run ci.yml --ref feature -f full=true",
        "workflow run security.yml --ref feature -f full=true",
    ]


def test_dry_run_sends_nothing(setup: Setup):
    out = setup.run("--full", "--dry-run")
    assert out.returncode == 0, out.stdout + out.stderr
    assert setup.dispatched() == []
    assert "would run: gh workflow run ci.yml --ref feature -f full=true" in out.stdout


def test_closed_pr_is_refused(setup: Setup):
    (setup.state / "state_name").write_text("CLOSED")
    out = setup.run()
    assert out.returncode == 1
    assert "the PR is CLOSED" in out.stdout
    assert setup.dispatched() == []


def test_unpushed_local_head_is_refused(setup: Setup):
    (setup.work / "f").write_text("y")
    git(setup.work, "commit", "-am", "two")
    out = setup.run()
    assert out.returncode == 1
    assert "local HEAD is not the PR head" in out.stdout
    assert setup.dispatched() == []


def test_other_branch_is_refused(setup: Setup):
    git(setup.work, "checkout", "-b", "other")
    out = setup.run()
    assert out.returncode == 1
    assert setup.dispatched() == []


def test_unknown_flag_and_bad_pr_are_usage_errors(setup: Setup):
    assert setup.run("--nope").returncode == 2
    bad = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(SCRIPT), "7;x"],
        cwd=setup.work,
        capture_output=True,
        text=True,
        env={"PATH": f"{setup.bin}:{os.environ['PATH']}", "HOME": str(setup.bin), "GH_RETRY_DELAYS": "0 0"},
        timeout=60,
        check=False,
    )
    assert bad.returncode == 2
    assert setup.dispatched() == []


def test_waits_until_both_runs_are_registered(setup: Setup):
    # PR 27 review: pr-watch started next must not read the draft's skipped checks before the dispatched runs exist
    out = setup.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert "both runs are registered on" in out.stdout


def test_runs_that_never_register_exit_3(setup: Setup):
    (setup.state / "no-runs").write_text("")
    out = setup.run(tries="1")
    assert out.returncode == 3
    assert "were not visible" in out.stderr


def test_prints_the_url_of_each_dispatched_run_and_says_they_are_not_in_the_checks_list(setup: Setup):
    # round 10 F5: the dispatched runs do not show in the PR's checks list, so the URLs are the way to follow them
    out = setup.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert "run ci.yml: https://x/runs/ci.yml\n" in out.stdout
    assert "run security.yml: https://x/runs/security.yml\n" in out.stdout
    assert "old-" not in out.stdout  # a run listed before the dispatch, on another sha, is never reported
    assert "do not show in the PR's checks list" in out.stdout


def test_a_url_that_cannot_be_found_prints_the_command_and_leaves_the_exit_status(setup: Setup):
    (setup.state / "no-urls").write_text("")
    out = setup.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert "could not find the URL of the ci.yml run" in out.stdout
    assert "gh run list --workflow ci.yml --branch feature --event workflow_dispatch" in out.stdout
    assert "https://x/runs/ci.yml" not in out.stdout


def test_a_run_listing_that_fails_does_not_fail_the_dispatch(setup: Setup):
    (setup.state / "list-fail").write_text("")
    out = setup.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert "could not find the URL of the security.yml run" in out.stdout


def test_dry_run_prints_no_run_urls(setup: Setup):
    out = setup.run("--dry-run")
    assert "run ci.yml:" not in out.stdout
