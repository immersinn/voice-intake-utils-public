# SPDX-License-Identifier: AGPL-3.0-or-later
"""pr-state.sh lists failed runs on earlier heads of the branch (retro F1)."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/gh/pr-state.sh"
HEAD = "9" * 40


def sha(c: str) -> str:
    return c * 40


FAKE_GH = r"""#!/bin/bash
# fake gh: serves pr-state.sh's calls from files in ./state next to it
d=$(dirname "$0")/state
case "$1 $2" in
  "repo view")
    if [ -e "$d/repo-fail-once" ]; then rm "$d/repo-fail-once"; echo "HTTP 502: Bad Gateway" >&2; exit 1; fi
    echo "o/r" ;;
  "pr view")
    [ ! -e "$d/view-fail" ] || exit 1
    case "$*" in
      *headRefOid*)
        draft=false; [ ! -e "$d/draft" ] || draft=true
        conc=SUCCESS; [ ! -e "$d/conclusion" ] || conc=$(cat "$d/conclusion")
        jq -n --arg h "$(cat "$d/head")" --argjson dr "$draft" --arg c "$conc" '{number: 7, url: "u", state: "OPEN",
          isDraft: $dr, baseRefName: "main",
          headRefName: "feature", headRefOid: $h,
          statusCheckRollup: [{__typename: "CheckRun", name: "ci", workflowName: "w", status: "COMPLETED",
                               conclusion: $c, startedAt: "2026-01-01T00:00:00Z", detailsUrl: "https://x/runs/1"}]}'
        ;;
      *)
        [ ! -e "$d/no-pr" ] || { echo 'no pull requests found for branch "feature"' >&2; exit 1; }
        if [ -e "$d/resolve-fail-n" ] && [ "$(cat "$d/resolve-fail-n")" -gt 0 ]; then
          echo $(($(cat "$d/resolve-fail-n") - 1)) >"$d/resolve-fail-n"
          echo "HTTP 502: Bad Gateway" >&2
          exit 1
        fi
        echo 7
        ;;
    esac
    ;;
  "run list") cat "$d/runs.json" ;;
  "run view")
    f="$d/jobs-$3"
    [ -e "$f" ] || exit 1
    q=${@: -1}  # the --jq filter is the last argument
    jq -r "$q" "$f"
    ;;
  "api "*)
    case "$*" in
      *actions/runs\?*) [ ! -e "$d/runs-fail" ] || exit 1
        [ -e "$d/druns.json" ] && cat "$d/druns.json" || echo '{"workflow_runs": []}' ;;
      *check-runs*)
        if [ -e "$d/checks-fail-n" ] && [ "$(cat "$d/checks-fail-n")" -gt 0 ]; then
          echo $(($(cat "$d/checks-fail-n") - 1)) >"$d/checks-fail-n"
          echo "HTTP 502: Bad Gateway (https://api.github.com/repos/o/r/commits/x/check-runs)" >&2
          exit 1
        fi
        [ -e "$d/dchecks.json" ] && cat "$d/dchecks.json" || echo '{"check_runs": []}' ;;
      *git/ref/heads*)
        if [ -e "$d/ref-404" ]; then echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi
        if [ -e "$d/ref-fail-once" ]; then rm "$d/ref-fail-once"; echo "HTTP 502: Bad Gateway" >&2; exit 1; fi
        echo "$(cat "$d/head")" ;;
      *.base.sha*) cat "$d/base" ;;
      *required_status_checks*) echo '["ci"]' ;;
      *reviews*) [ -e "$d/reviews.json" ] && cat "$d/reviews.json" || echo '[]' ;;
      *timeline*) echo '[]' ;;
      *graphql*) [ ! -e "$d/threads-fail" ] || { echo "HTTP 500: Server Error" >&2; exit 1; }
        nodes='[]'; [ ! -e "$d/threads.json" ] || nodes=$(cat "$d/threads.json")
        echo "{\"data\":{\"repository\":{\"pullRequest\":{\"reviewThreads\":{\"nodes\":$nodes}}}}}" ;;
      *copilot_internal/user*)
        if [ -e "$d/quota-fail-n" ] && [ "$(cat "$d/quota-fail-n")" -gt 0 ]; then
          echo $(($(cat "$d/quota-fail-n") - 1)) >"$d/quota-fail-n"
          echo "HTTP 502: Bad Gateway" >&2
          exit 1
        fi
        [ -e "$d/quota.json" ] || exit 1
        cat "$d/quota.json"
        ;;
      *) echo '[]' ;;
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
        git(tmp_path, "init", "-b", "feature", str(self.work))
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.work, "config", k, v)
        (self.work / "f").write_text("x")
        git(self.work, "add", "f")
        git(self.work, "commit", "-m", "one")
        self.bin = tmp_path / "bin"
        self.state = self.bin / "state"
        self.state.mkdir(parents=True)
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        (self.state / "head").write_text(HEAD)
        self.runs([])

    def runs(self, runs: list[dict]) -> None:
        (self.state / "runs.json").write_text(json.dumps(runs))

    def jobs(self, run_id: int, names: list[str]) -> None:
        body = {
            "jobs": [{"name": n, "conclusion": "failure"} for n in names] + [{"name": "ok", "conclusion": "success"}]
        }
        (self.state / f"jobs-{run_id}").write_text(json.dumps(body))

    def quota(self, has_quota: object) -> None:
        body = {
            "quota_reset_date_utc": "2026-12-01T00:00:00.000Z",
            "quota_snapshots": {"premium_interactions": {"has_quota": has_quota}},
        }
        (self.state / "quota.json").write_text(json.dumps(body))

    def lines(self, script: Path = SCRIPT) -> list[str]:
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.bin), "GH_RETRY_DELAYS": "0 0"}
        out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(script), "7"],
            cwd=self.work,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        return out.stdout.splitlines()

    def line(self, key: str = "earlier_failures:", script: Path = SCRIPT) -> str:
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.bin), "GH_RETRY_DELAYS": "0 0"}
        out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
            ["/bin/bash", str(script), "7"],
            cwd=self.work,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        if script == SCRIPT:
            assert out.returncode == 0, out.stderr
        return next(ln for ln in out.stdout.splitlines() if ln.startswith(key))


def run(rid: int, head: str, wf: str, conclusion: str, at: str) -> dict:
    return {"databaseId": rid, "headSha": head, "workflowName": wf, "conclusion": conclusion, "createdAt": at}


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_no_runs_prints_none(setup: Setup):
    assert setup.line() == "earlier_failures: none"


def test_one_earlier_failure_is_listed_with_its_job(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("a"), "Security", "success", "2026-01-01T00:00:01Z"),
            run(3, HEAD, "CI", "success", "2026-01-02T00:00:00Z"),
        ]
    )
    setup.jobs(1, ["e2e"])
    assert setup.line() == "earlier_failures: aaaaaaa CI/e2e"


def test_workflow_name_alone_when_jobs_are_unavailable(setup: Setup):
    setup.runs([run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z")])
    assert setup.line() == "earlier_failures: aaaaaaa CI"


def test_several_failures_are_comma_separated(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "failure", "2026-01-02T00:00:00Z"),
        ]
    )
    setup.jobs(1, ["e2e", "py test"])
    assert setup.line() == "earlier_failures: bbbbbbb CI, aaaaaaa CI/e2e, aaaaaaa CI/py test"


def test_failures_before_the_last_all_green_head_are_not_listed(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "success", "2026-01-02T00:00:00Z"),
            run(3, sha("c"), "CI", "failure", "2026-01-03T00:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: ccccccc CI"


def test_a_rerun_that_passed_clears_the_failure(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("a"), "CI", "success", "2026-01-01T01:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: none"


def test_the_heads_own_failure_is_not_listed(setup: Setup):
    setup.runs([run(1, HEAD, "CI", "failure", "2026-01-02T00:00:00Z")])
    assert setup.line() == "earlier_failures: none"


def test_cancelled_runs_are_not_failures(setup: Setup):
    # code review of PR 26: every workflow cancels the run on the previous head when a push arrives
    setup.runs(
        [
            run(1, sha("a"), "CI", "success", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "cancelled", "2026-01-02T00:00:00Z"),
            run(3, sha("c"), "CI", "failure", "2026-01-03T00:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: ccccccc CI"


def test_only_cancelled_runs_do_not_hide_older_failures_or_end_the_scan(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "cancelled", "2026-01-02T00:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: aaaaaaa CI"


def test_a_rerun_of_an_old_head_does_not_hide_later_failures(setup: Setup):
    # heads are ordered by their first run: a later green re-run of head a must not become the cut-off before head b
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "failure", "2026-01-02T00:00:00Z"),
            run(3, sha("a"), "CI", "success", "2026-01-03T00:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: bbbbbbb CI"


def test_unparsable_run_list_reads_unknown_and_the_script_goes_on(setup: Setup):
    (setup.state / "runs.json").write_text("warning: not json\n")
    assert setup.line() == "earlier_failures: unknown (could not parse gh run list)"
    assert setup.line("unresolved_threads:") == "unresolved_threads: 0"


@pytest.mark.parametrize(
    ("has_quota", "expected"),
    [
        (True, "copilot_quota: ok"),
        (False, "copilot_quota: exhausted (resets 2026-12-01T00:00:00.000Z)"),
        ("x", "copilot_quota: unknown"),
    ],
)
def test_pr_state_reports_the_copilot_quota(setup: Setup, has_quota: object, expected: str):
    setup.quota(has_quota)
    assert setup.line("copilot_quota:") == expected


def test_pr_state_quota_reads_unknown_when_the_endpoint_fails(setup: Setup):
    assert setup.line("copilot_quota:") == "copilot_quota: unknown"


COPILOT = ROOT / "deploy/gh/pr-copilot.sh"


@pytest.mark.parametrize(
    ("has_quota", "expected"),
    [
        (True, "[ok]     Copilot premium-request quota available"),
        (False, "[REFUSE] Copilot premium-request quota is used up"),
        (None, "[REFUSE] could not read the Copilot quota"),
    ],
)
def test_pr_copilot_refuses_without_quota(setup: Setup, has_quota: object, expected: str):
    # round 4 F7: a used-up premium quota pauses Copilot, and an unreadable one is not taken as available
    if has_quota is not None:
        setup.quota(has_quota)
    assert setup.line(expected, script=COPILOT).startswith(expected)


def covering_record(setup: Setup) -> None:
    """The PR changes g relative to origin/main; a passing code-review record for the checkout's head lists it."""
    (setup.state / "base").write_text(git(setup.work, "rev-parse", "HEAD"))  # the PR's base as GitHub reports it
    (setup.work / "g").write_text("y")
    git(setup.work, "add", "g")
    git(setup.work, "commit", "-m", "work")
    head = git(setup.work, "rev-parse", "HEAD")
    base = (setup.state / "base").read_text()
    folder = setup.work / "openspec/reviews"
    folder.mkdir(parents=True)
    (folder / "r.md").write_text(
        f"Kind: code-review\nTarget: feature\nBase: {base}\nHead: {head}\nSince: -\nVerdict: pass\n\n"
        "## Diff files\n\n- g (+1 -0)\n\n## Files reviewed\n\n- g\n\n## Findings\n"
    )


def test_pr_copilot_refuses_without_a_review_record(setup: Setup):
    # round 6 F5 and Q1: Copilot waits for our own code-review, proven by a checked record
    setup.quota(True)
    (setup.state / "base").write_text(git(setup.work, "rev-parse", "HEAD"))  # the PR's base as GitHub reports it
    (setup.work / "g").write_text("y")
    git(setup.work, "add", "g")
    git(setup.work, "commit", "-m", "work")
    head = git(setup.work, "rev-parse", "--short", "HEAD")
    line = setup.line("[REFUSE] no checked code-review record", script=COPILOT)
    assert "files no checked code-review record reviewed: g" in line
    assert f"covers head {head}" in line
    assert "--since <that commit>" in line and "review-record.py new and check" in line


def test_pr_copilot_goes_on_with_a_covering_record(setup: Setup):
    setup.quota(True)
    covering_record(setup)
    git(setup.work, "add", "-A")
    git(setup.work, "commit", "-m", "record")
    assert setup.line("[ok]     covered by", script=COPILOT).startswith("[ok]     covered by openspec/reviews/r.md")


def test_pr_copilot_goes_on_when_the_only_later_commit_adds_a_record(setup: Setup):
    setup.quota(True)
    covering_record(setup)
    git(setup.work, "add", "-A")
    git(setup.work, "commit", "-m", "record")
    (setup.work / "openspec/reviews/r2.md").write_text("Kind: ci-review\nVerdict: pending\n")
    git(setup.work, "add", "-A")
    git(setup.work, "commit", "-m", "another record")
    assert setup.line("[ok]     covered by", script=COPILOT).startswith("[ok]     covered by openspec/reviews/r.md")


def test_a_cancelled_workflow_keeps_its_head_from_being_the_green_cut_off(setup: Setup):
    # Copilot on PR 26: head b's Security passed but its CI was cancelled, so b is unknown, not all-green
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "cancelled", "2026-01-02T00:00:00Z"),
            run(3, sha("b"), "Security", "success", "2026-01-02T00:00:01Z"),
        ]
    )
    assert setup.line() == "earlier_failures: aaaaaaa CI"


def test_an_unfinished_run_keeps_its_head_unknown(setup: Setup):
    setup.runs(
        [
            run(1, sha("a"), "CI", "failure", "2026-01-01T00:00:00Z"),
            run(2, sha("b"), "CI", "", "2026-01-02T00:00:00Z"),
        ]
    )
    assert setup.line() == "earlier_failures: aaaaaaa CI"


def test_a_full_run_list_without_a_green_cut_off_says_older_runs_were_not_read(setup: Setup):
    # Copilot round 2 on PR 26: at the 100-run limit, older failures may lie beyond the list
    many = [run(i, sha("a"), f"W{i}", "cancelled", f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z") for i in range(99)]
    setup.runs([*many, run(200, sha("b"), "CI", "failure", "2026-01-02T00:00:00Z")])
    assert setup.line() == (
        "earlier_failures: bbbbbbb CI; older runs not read (more than 100, no all-green head among them)"
    )


def test_a_full_run_list_with_no_failure_reads_unknown(setup: Setup):
    setup.runs([run(i, sha("a"), f"W{i}", "cancelled", "2026-01-01T00:00:00Z") for i in range(100)])
    assert (
        setup.line() == "earlier_failures: unknown (older runs not read (more than 100, no all-green head among them))"
    )


def test_at_the_limit_the_oldest_head_is_never_the_green_cut_off(setup: Setup):
    # Copilot round 3 on PR 26: the oldest head's failed CI run may be past the limit while its Security run is listed
    newer = [run(i, sha("c"), f"W{i}", "cancelled", "2026-01-03T00:00:00Z") for i in range(99)]
    setup.runs([run(500, sha("a"), "Security", "success", "2026-01-01T00:00:00Z"), *newer])
    assert (
        setup.line() == "earlier_failures: unknown (older runs not read (more than 100, no all-green head among them))"
    )


@pytest.mark.parametrize(
    ("draft", "conclusion", "expected"),
    [
        (True, "SKIPPED", True),
        (False, "SKIPPED", False),  # a ready PR with heavy jobs skipped is normal
        (True, "SUCCESS", False),  # a draft with real results from a dispatch
    ],
)
def test_draft_all_skipped_line(setup: Setup, draft: bool, conclusion: str, expected: bool):
    if draft:
        (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text(conclusion)
    env = {"PATH": f"{setup.bin}:{os.environ['PATH']}", "HOME": str(setup.bin), "GH_RETRY_DELAYS": "0 0"}
    out = subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(SCRIPT), "7"],
        cwd=setup.work,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert ("ci: skipped (draft; dispatch with deploy/gh/pr-ci.sh 7)" in lines) is expected


def test_pr_copilot_refuses_a_draft_whose_ci_was_all_skipped(setup: Setup):
    # tiered CI (user, 2026-11-26): a draft runs no job, so its all-skipped checks prove nothing before marking it ready
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    setup.quota(True)
    line = setup.line("[REFUSE] no CI job ran", script=COPILOT)
    assert line.startswith("[REFUSE] no CI job ran on the head for ci or security")


def test_a_dispatched_run_not_started_yet_counts_as_pending_on_a_draft(setup: Setup):
    # PR 27 review: right after pr-ci.sh the dispatched run exists but has no check runs yet
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    runs = {"workflow_runs": [{"name": "ci", "status": "queued", "check_suite_id": 5, "html_url": "https://x/runs/9"}]}
    (setup.state / "druns.json").write_text(json.dumps(runs))
    assert setup.line("checks:") == "checks: pass=1 fail=0 pending=1 total=2"
    assert setup.line("pending:") == "pending: (ci run queued)"


def dispatched(setup: Setup, runs: list[dict], checks: list[dict]) -> None:
    (setup.state / "druns.json").write_text(json.dumps({"workflow_runs": runs}))
    (setup.state / "dchecks.json").write_text(json.dumps({"check_runs": checks}))


def crun(name: str, conclusion: str, suite: int, status: str = "completed") -> dict:
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion if status == "completed" else None,
        "started_at": "2026-01-02T00:00:00Z",
        "details_url": f"https://x/runs/{suite}/job/{suite}0",
        "check_suite": {"id": suite},
    }


def test_check_runs_larger_than_one_argument_still_work(setup: Setup):
    """PR 29: 167 KB of check runs broke `jq --argjson` (an argument holds at most 128 KiB); it exited silently."""
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    big = [{**crun("lint", "success", 5), "output": {"summary": "x" * 4000}} for _ in range(50)]  # about 200 KB
    dispatched(setup, [{"name": "ci", "status": "completed", "check_suite_id": 5}], big)
    assert len((setup.state / "dchecks.json").read_text()) > 128 * 1024
    assert setup.line("checks:") == "checks: pass=2 fail=0 pending=0 total=2"


def test_dispatched_results_on_a_draft_outrank_the_skipped_checks(setup: Setup):
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    dispatched(setup, [{"name": "ci", "status": "completed", "check_suite_id": 5}], [crun("lint", "success", 5)])
    assert setup.line("checks:") == "checks: pass=2 fail=0 pending=0 total=2"
    assert not any(ln.startswith("ci: skipped") for ln in setup.lines())


def test_a_ready_pr_reads_dispatched_results_too(setup: Setup):
    # Copilot on PR 27: pr-ci.sh --full on a ready PR must not be hidden behind the PR's older green checks
    dispatched(
        setup,
        [{"name": "ci", "status": "in_progress", "check_suite_id": 5}],
        [crun("docker-build", "", 5, status="in_progress")],
    )
    assert setup.line("pending:").startswith("pending: (ci run in_progress), docker-build")


def test_a_running_dispatch_stays_pending_after_its_first_job_finished(setup: Setup):
    # Copilot on PR 27: later jobs of the run have not registered yet; the placeholder keeps the watcher waiting
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    dispatched(setup, [{"name": "ci", "status": "in_progress", "check_suite_id": 5}], [crun("changes", "success", 5)])
    assert setup.line("pending:") == "pending: (ci run in_progress)"


def test_an_optional_manual_workflow_is_no_ci_evidence(setup: Setup):
    # Copilot on PR 27: a green stt-real dispatch must not make an all-skipped draft look checked
    (setup.state / "draft").write_text("")
    (setup.state / "conclusion").write_text("SKIPPED")
    dispatched(setup, [{"name": "stt-real", "status": "completed", "check_suite_id": 6}], [crun("real", "success", 6)])
    assert "ci: skipped (draft; dispatch with deploy/gh/pr-ci.sh 7)" in setup.lines()


def run_state(setup: Setup, script: Path = SCRIPT) -> subprocess.CompletedProcess[str]:
    env = {"PATH": f"{setup.bin}:{os.environ['PATH']}", "HOME": str(setup.bin), "GH_RETRY_DELAYS": "0 0"}
    return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(script), "7"],
        cwd=setup.work,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_a_dispatch_cancelled_before_any_job_fails_instead_of_vanishing(setup: Setup):
    # Copilot round 2 on PR 27: a ready PR's older green checks must not stand for a cancelled --full run
    dispatched(setup, [{"name": "ci", "status": "completed", "conclusion": "cancelled", "check_suite_id": 5}], [])
    assert setup.line("checks:") == "checks: pass=1 fail=1 pending=0 total=2"
    assert setup.line("failing:") == "failing: (ci run cancelled)"


def test_only_the_latest_dispatch_per_workflow_adds_a_placeholder(setup: Setup):
    runs = [
        {
            "name": "ci",
            "status": "completed",
            "conclusion": "cancelled",
            "check_suite_id": 5,
            "created_at": "2026-01-01",
        },
        {"name": "ci", "status": "completed", "conclusion": "success", "check_suite_id": 6, "created_at": "2026-01-02"},
    ]
    dispatched(setup, runs, [crun("lint", "success", 6)])
    assert setup.line("checks:") == "checks: pass=2 fail=0 pending=0 total=2"


def test_a_failed_dispatch_lookup_stops_instead_of_falling_back(setup: Setup):
    # Copilot round 2 on PR 27: a failed REST lookup must not leave only the PR's own (possibly stale) checks
    (setup.state / "runs-fail").write_text("")
    out = run_state(setup)
    assert out.returncode != 0
    assert not any(ln.startswith("checks:") for ln in out.stdout.splitlines())


def test_a_transient_check_runs_failure_is_retried_with_normal_output(setup: Setup):
    # round 5 F8: PR 25's check-runs lookup failed once and the script died silently; a retry now answers
    (setup.state / "checks-fail-n").write_text("2")
    out = run_state(setup)
    assert out.returncode == 0, out.stderr
    assert out.stderr == "" or "error:" not in out.stderr
    assert "checks: pass=1 fail=0 pending=0 total=1" in out.stdout.splitlines()
    assert (setup.state / "checks-fail-n").read_text().strip() == "0"


def test_three_failed_tries_print_the_reason_and_exit_2(setup: Setup):
    (setup.state / "checks-fail-n").write_text("3")
    out = run_state(setup)
    assert out.returncode == 2
    assert "error: reading the check runs of " + HEAD[:7] + ": HTTP 502: Bad Gateway" in out.stderr
    assert "after 3 tries" in out.stderr
    assert any(ln.startswith("branch:") for ln in out.stdout.splitlines())
    assert not any(ln.startswith("checks:") for ln in out.stdout.splitlines())


def run_state_noarg(setup: Setup) -> subprocess.CompletedProcess[str]:
    env = {"PATH": f"{setup.bin}:{os.environ['PATH']}", "HOME": str(setup.bin), "GH_RETRY_DELAYS": "0 0"}
    return subprocess.run(  # noqa: S603 -- fixed argv, the repository's own script
        ["/bin/bash", str(SCRIPT)], cwd=setup.work, capture_output=True, text=True, env=env, timeout=60, check=False
    )


def test_a_transient_pr_lookup_failure_is_retried(setup: Setup):
    (setup.state / "resolve-fail-n").write_text("2")
    out = run_state_noarg(setup)
    assert out.returncode == 0, out.stderr
    assert "pr: 7" in out.stdout.splitlines()


def test_a_failed_pr_lookup_exits_2_and_is_not_pr_none(setup: Setup):
    # round 5 F8 review: one 502 on the lookup used to print "pr: none" and exit 0
    (setup.state / "resolve-fail-n").write_text("3")
    out = run_state_noarg(setup)
    assert out.returncode == 2
    assert "error: looking up the pull request of the current branch: HTTP 502: Bad Gateway" in out.stderr
    assert "pr: none" not in out.stdout


def test_a_branch_without_a_pr_is_still_pr_none(setup: Setup):
    (setup.state / "no-pr").write_text("")
    out = run_state_noarg(setup)
    assert out.returncode == 0, out.stderr
    assert "pr: none" in out.stdout.splitlines()
    assert "error:" not in out.stderr


def test_a_transient_quota_failure_is_retried(setup: Setup):
    setup.quota(True)
    (setup.state / "quota-fail-n").write_text("2")
    assert setup.line("copilot_quota:") == "copilot_quota: ok"


def test_a_quota_that_keeps_failing_falls_back_to_unknown_without_an_error_line(setup: Setup):
    (setup.state / "quota-fail-n").write_text("5")
    out = run_state(setup)
    assert out.returncode == 0, out.stderr
    assert "copilot_quota: unknown" in out.stdout.splitlines()
    assert "error:" not in out.stderr


def test_a_failed_pr_view_exits_2_with_a_message(setup: Setup):
    (setup.state / "view-fail").write_text("")
    out = run_state(setup)
    assert out.returncode == 2
    assert "error: reading PR 7: gh failed without a message" in out.stderr


def test_a_failed_threads_read_is_not_printed_as_zero(setup: Setup):
    (setup.state / "threads-fail").write_text("")
    out = run_state(setup)
    assert out.returncode == 2
    assert "error: reading the review threads of PR 7: HTTP 500: Server Error" in out.stderr
    assert not any(ln.startswith("unresolved_threads:") for ln in out.stdout.splitlines())


def test_a_failed_pr_view_is_not_masked(setup: Setup):
    (setup.state / "view-fail").write_text("")
    out = run_state(setup)
    assert out.returncode != 0
    assert not any(ln.startswith("checks:") for ln in out.stdout.splitlines())


def test_a_ready_pr_needs_its_own_runs_not_its_draft_dispatch(setup: Setup):
    # Copilot round 2 on PR 27: just after ready, the PR's own checks are still the draft's skipped ones;
    # a light dispatch from the draft days must not stand in for the run that marking it ready starts
    (setup.state / "conclusion").write_text("SKIPPED")
    setup.quota(True)
    runs = [
        {"name": "ci", "status": "completed", "conclusion": "success", "check_suite_id": 5},
        {"name": "security", "status": "completed", "conclusion": "success", "check_suite_id": 6},
    ]
    dispatched(setup, runs, [crun("lint", "success", 5), crun("secrets", "success", 6)])
    assert setup.line("[REFUSE] no CI job ran", script=COPILOT).startswith("[REFUSE] no CI job ran")


def test_a_transient_repo_lookup_is_retried(setup: Setup):
    """Copilot round 2 on PR 29: gh_init's `gh repo view` went around the retry, so one 502 aborted every script."""
    (setup.state / "repo-fail-once").write_text("")
    out = run_state(setup)
    assert out.returncode == 0, out.stderr
    assert "pr: 7" in out.stdout.splitlines()
    assert not (setup.state / "repo-fail-once").exists()


def test_a_transient_remote_branch_read_is_retried(setup: Setup):
    (setup.state / "ref-fail-once").write_text("")
    out = run_state(setup)
    sync = [ln for ln in out.stdout.splitlines() if ln.startswith("sync: ")]
    assert sync and "unknown" not in sync[0], out.stdout


def test_an_unpushed_branch_is_not_an_error(setup: Setup):
    (setup.state / "ref-404").write_text("")
    out = run_state(setup)
    assert out.returncode == 0, out.stderr
    assert "error:" not in out.stderr
    assert any(ln.startswith("sync: ") and "unknown" not in ln for ln in out.stdout.splitlines())


def test_pr_copilot_refuses_apart_when_the_base_commit_is_not_in_the_clone(setup: Setup):
    setup.quota(True)
    (setup.state / "base").write_text("1" * 40)
    line = setup.line("[REFUSE] fetch origin", script=COPILOT)
    assert "the PR's base commit is not in this clone" in line
    assert "no checked code-review record" not in line


def counter_file(setup: Setup) -> Path:
    return setup.work / ".git/voiceintake/review-rounds.json"


def test_pr_state_prints_the_review_rounds_of_the_branch(setup: Setup):
    # round 9 F2: the count is read-only and shown with the rest of the state
    assert setup.line("review_rounds:") == "review_rounds: 0 of 3 in this window"
    assert not counter_file(setup).exists()  # reading it wrote nothing
    counter_file(setup).parent.mkdir(parents=True)
    entries = [{"type": "round", "record": "openspec/reviews/gone.md"}] * 2
    counter_file(setup).write_text(json.dumps({"feature": entries, "other": entries * 2}))
    before = counter_file(setup).read_text()
    assert setup.line("review_rounds:") == "review_rounds: 2 of 3 in this window"
    assert counter_file(setup).read_text() == before


def test_pr_state_reads_review_rounds_unknown_and_still_succeeds_when_the_counter_is_bad(setup: Setup):
    counter_file(setup).parent.mkdir(parents=True)
    counter_file(setup).write_text("{not json")
    assert setup.line("review_rounds:") == "review_rounds: unknown"  # line() asserts exit status 0
    assert counter_file(setup).read_text() == "{not json"
