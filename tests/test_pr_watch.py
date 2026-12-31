# SPDX-License-Identifier: AGPL-3.0-or-later
"""pr-watch.sh waits for the pushed head to show on the PR, not reporting on the previous head (retro F10)."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/gh/pr-watch.sh"
OLD = "a" * 40

FAKE_GH = r"""#!/bin/bash
# fake gh: serves what pr-watch.sh asks for from files next to it
d=$(dirname "$0")/state
case "$1 $2" in
  "repo view") echo "o/r" ;;
  "pr view")
    [ ! -e "$d/view-fail" ] || { echo "HTTP 500: boom" >&2; exit 1; }
    case "$*" in
      *headRefOid*)
        n=$(($(cat "$d/calls" 2>/dev/null || echo 0) + 1))
        echo "$n" >"$d/calls"
        if [ "$n" -le "$(cat "$d/switch_after")" ]; then head=$(cat "$d/old"); else head=$(cat "$d/new"); fi
        draft=false; [ ! -e "$d/draft" ] || draft=true
        conc=SUCCESS; [ ! -e "$d/conclusion" ] || conc=$(cat "$d/conclusion")
        url=https://x/runs/1; [ ! -e "$d/url" ] || url=$(cat "$d/url")
        jq -n --arg h "$head" --arg b "$(cat "$d/branch")" --argjson dr "$draft" --arg c "$conc" \
          --arg u "$url" '{number: 7, url: "u",
          state: "OPEN", isDraft: $dr,
          baseRefName: "main", headRefName: $b, headRefOid: $h,
          statusCheckRollup: [{__typename: "CheckRun", name: "ci", workflowName: "w", status: "COMPLETED",
                               conclusion: $c, startedAt: "2026-01-01T00:00:00Z", detailsUrl: $u}]}'
        ;;
      *) echo 7 ;;
    esac
    ;;
  "run view") echo "log not found: 9" >&2; exit 1 ;;
  "api "*)
    case "$*" in
      *actions/jobs*)
        if [ -e "$d/job_fail_once" ]; then rm "$d/job_fail_once"; echo "HTTP 502: Bad Gateway" >&2; exit 1; fi
        [ -e "$d/job.json" ] || exit 1; jq -r "${@: -1}" "$d/job.json" ;;
      *annotations*) jq -r "${@: -1}" "$d/annotations.json" ;;
      *actions/runs\?*) echo '{"workflow_runs": []}' ;;
      *check-runs*) echo '{"check_runs": []}' ;;
      *) echo '["ci"]' ;;
    esac
    ;;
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
        origin = tmp_path / "origin.git"
        git(tmp_path, "init", "--bare", "-b", "main", str(origin))
        git(tmp_path, "init", "-b", "feature", str(self.work))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.work, "config", k, v)
        git(self.work, "remote", "add", "origin", str(origin))
        (self.work / "f").write_text("x")
        git(self.work, "add", "f")
        git(self.work, "commit", "-m", "one")
        git(self.work, "push", "-u", "origin", "feature")
        self.new = git(self.work, "rev-parse", "HEAD")
        self.bin = tmp_path / "bin"
        state = self.bin / "state"
        state.mkdir(parents=True)
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        for name, value in (("old", OLD), ("new", self.new), ("branch", "feature"), ("switch_after", "3")):
            (state / name).write_text(value)
        self.state = state

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        environ = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.bin),
            "GH_RETRY_DELAYS": "0 0",
            "WATCH_INTERVAL": "1",
            **env,
        }
        return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(SCRIPT), "7", *args],
            cwd=self.work,
            capture_output=True,
            text=True,
            env=environ,
            timeout=60,
            check=False,
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_pushed_head_is_awaited_and_reported(setup: Setup):
    out = setup.run()
    assert out.returncode == 0, out.stderr
    assert "waiting for the PR head to reach " + setup.new[:7] + " (GitHub shows aaaaaaa)" in out.stdout
    result = next(line for line in out.stdout.splitlines() if line.startswith("RESULT"))
    assert f"head={setup.new[:7]}" in result
    assert "head aaaaaaa:" not in out.stdout


def test_explicit_head_that_never_shows_exits_7(setup: Setup):
    (setup.state / "switch_after").write_text("1000")
    out = setup.run("--head", setup.new[:9], WATCH_HEAD_GRACE="2")
    assert out.returncode == 7
    assert "did not reach" in out.stderr
    assert "RESULT" not in out.stdout
    assert "pass=" not in out.stdout


@pytest.mark.parametrize("bad", ["abc", "xyz1234", "g" * 8, "a" * 41])
def test_bad_head_is_a_usage_error(setup: Setup, bad: str):
    out = setup.run("--head", bad)
    assert out.returncode == 2
    assert "--head" in out.stderr
    assert not (setup.state / "calls").exists()


def test_head_without_a_value_is_a_usage_error(setup: Setup):
    out = setup.run("--head")
    assert out.returncode == 2


def test_other_branch_does_not_wait(setup: Setup):
    git(setup.work, "checkout", "-b", "other")
    (setup.state / "switch_after").write_text("1000")
    out = setup.run()
    assert out.returncode == 0, out.stderr
    assert "waiting for the PR head" not in out.stdout
    assert "RESULT: passed head=aaaaaaa" in out.stdout


def test_unpushed_local_head_does_not_wait(setup: Setup):
    (setup.work / "f").write_text("y")
    git(setup.work, "commit", "-am", "two")
    (setup.state / "switch_after").write_text("0")
    out = setup.run()
    assert out.returncode == 0, out.stderr
    assert "waiting for the PR head" not in out.stdout
    assert "unpushed commits" in out.stderr


def test_push_from_elsewhere_with_a_stale_tracking_ref_does_not_wait(setup: Setup, tmp_path: Path):
    # Another clone pushes B; this checkout still has HEAD = origin/feature = A locally. The PR shows B, so the watch
    # must report on B instead of waiting for A (it fetches before deciding what it expects).
    other = tmp_path / "other"
    git(tmp_path, "clone", "-b", "feature", str(tmp_path / "origin.git"), str(other))
    for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
        git(other, "config", k, v)
    (other / "g").write_text("z")
    git(other, "add", "g")
    git(other, "commit", "-m", "elsewhere")
    git(other, "push", "origin", "feature")
    pushed = git(other, "rev-parse", "HEAD")
    (setup.state / "new").write_text(pushed)
    (setup.state / "switch_after").write_text("0")
    out = setup.run()
    assert out.returncode == 0, out.stderr
    assert "waiting for the PR head" not in out.stdout
    assert f"RESULT: passed head={pushed[:7]}" in out.stdout


def test_timeout_applies_while_waiting_for_the_head(setup: Setup):
    (setup.state / "switch_after").write_text("1000")
    out = setup.run("--head", setup.new[:9], "--timeout", "2")
    assert out.returncode == 3
    assert "TIMEOUT" in out.stdout


def test_draft_with_every_check_skipped_exits_8(setup: Setup):
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    (setup.state / "switch_after").write_text("0")
    out = setup.run()
    assert out.returncode == 8, out.stdout + out.stderr
    assert "draft PR: CI skipped every job; dispatch it with deploy/gh/pr-ci.sh 7, then watch again" in out.stderr
    assert "RESULT: passed" not in out.stdout


def test_draft_with_dispatched_checks_passing_exits_0(setup: Setup):
    (setup.state / "draft").write_text("")
    (setup.state / "switch_after").write_text("0")
    out = setup.run()
    assert out.returncode == 0, out.stderr
    assert "RESULT: passed" in out.stdout


def test_ready_pr_whose_only_checks_are_skipped_is_not_green(setup: Setup):
    # Copilot on PR 27: right after a draft is marked ready, its skipped checks are all there is until the new runs
    # register; pr-watch waits out the grace, then says no CI job ran instead of reporting success
    (setup.state / "conclusion").write_text("SKIPPED")
    (setup.state / "switch_after").write_text("0")
    out = setup.run(WATCH_GRACE="2")
    assert out.returncode == 8, out.stdout + out.stderr
    assert "no CI job ran on head" in out.stderr
    assert "RESULT: passed" not in out.stdout


def test_five_failed_polls_exit_2_not_0(setup: Setup):
    # round 5 F8: "gh failed 5 times in a row" must end the watch with exit 2, with gh's own message in the output
    (setup.state / "view-fail").write_text("")
    out = setup.run(WATCH_INTERVAL="0")
    assert out.returncode == 2, out.stdout + out.stderr
    assert "error: reading PR 7: HTTP 500: boom (after 3 tries)" in out.stderr
    assert "gh failed 5 times in a row" in out.stderr


def test_never_started_job_shows_its_annotation_instead_of_no_log(setup: Setup):
    # round 5 F8: GitHub refused to start the job (billing); the reason is the check run's annotation
    (setup.state / "conclusion").write_text("FAILURE")
    (setup.state / "switch_after").write_text("0")
    (setup.state / "url").write_text("https://github.com/o/r/actions/runs/5/job/9")
    msg = "The job was not started because recent account payments have failed.\nSecond line."
    (setup.state / "annotations.json").write_text(json.dumps([{"message": msg}]))
    (setup.state / "job.json").write_text(json.dumps({"steps": []}))
    out = setup.run()
    assert out.returncode == 1, out.stdout + out.stderr
    first = "The job was not started because recent account payments have failed."
    assert f"(no log; GitHub's annotation: {first})" in out.stdout
    assert "no log yet" not in out.stdout


def test_a_long_multiline_annotation_keeps_its_first_line(setup: Setup):
    """CI flake on PR 28: under `pipefail`, `head -n 1` closing the pipe early made the annotation read fail (SIGPIPE),
    so the note was lost; a long message makes that early close near-certain."""
    (setup.state / "conclusion").write_text("FAILURE")
    (setup.state / "switch_after").write_text("0")
    (setup.state / "url").write_text("https://github.com/o/r/actions/runs/5/job/9")
    msg = "The job was not started.\n" + "more detail\n" * 50000
    (setup.state / "annotations.json").write_text(json.dumps([{"message": msg}]))
    (setup.state / "job.json").write_text(json.dumps({"steps": []}))
    out = setup.run()
    assert "(no log; GitHub's annotation: The job was not started.)" in out.stdout, out.stdout


def test_a_transient_failure_reading_the_job_is_retried(setup: Setup):
    """Copilot on PR 29: the job read went around the retry, so one 502 hid the refusal reason."""
    (setup.state / "conclusion").write_text("FAILURE")
    (setup.state / "switch_after").write_text("0")
    (setup.state / "url").write_text("https://github.com/o/r/actions/runs/5/job/9")
    (setup.state / "annotations.json").write_text(json.dumps([{"message": "The job was not started."}]))
    (setup.state / "job.json").write_text(json.dumps({"steps": []}))
    (setup.state / "job_fail_once").write_text("")
    out = setup.run()
    assert "(no log; GitHub's annotation: The job was not started.)" in out.stdout
    assert not (setup.state / "job_fail_once").exists()


def test_failed_job_without_an_annotation_keeps_the_no_log_line(setup: Setup):
    (setup.state / "conclusion").write_text("FAILURE")
    (setup.state / "switch_after").write_text("0")
    (setup.state / "url").write_text("https://github.com/o/r/actions/runs/5/job/9")
    (setup.state / "annotations.json").write_text("[]")
    (setup.state / "job.json").write_text(json.dumps({"steps": []}))
    out = setup.run()
    assert out.returncode == 1
    assert "(no log yet: log not found: 9)" in out.stdout


def test_a_job_that_ran_keeps_the_no_log_line_even_with_an_annotation(setup: Setup):
    # round 5 F8 review: an ordinary failure has steps; its annotation ("exit code 1") must not replace the log line
    (setup.state / "conclusion").write_text("FAILURE")
    (setup.state / "switch_after").write_text("0")
    (setup.state / "url").write_text("https://github.com/o/r/actions/runs/5/job/9")
    (setup.state / "annotations.json").write_text(json.dumps([{"message": "Process completed with exit code 1."}]))
    (setup.state / "job.json").write_text(json.dumps({"steps": [{"name": "run"}]}))
    out = setup.run()
    assert out.returncode == 1
    assert "(no log yet: log not found: 9)" in out.stdout
    assert "annotation" not in out.stdout
