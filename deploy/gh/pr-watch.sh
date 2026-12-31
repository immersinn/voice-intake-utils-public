#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Wait until every REQUIRED check is present on the pull request's CURRENT head and every check has finished, then print the
# check table (read-only).
#   deploy/gh/pr-watch.sh [PR] [--timeout SECONDS] [--copilot] [--fail-fast] [--head SHA]
# PR must be all digits (anything else is refused) and defaults to the pull request of the current branch. Meant to run as a
# background command (a foreground sleep is blocked for agents): the harness reports when it exits. Polls every WATCH_INTERVAL
# seconds (default 25); --timeout defaults to 1800; WATCH_GRACE (default 120) and WATCH_REQUIRED_GRACE (default 600) are the
# grace periods in seconds, see below.
#   --copilot    also wait for a Copilot review OF THE CURRENT HEAD (the review's commit_id must equal the head; a review of an
#                older head does not count). Waits only while a request is pending (made after the latest Copilot review);
#                with no review of the head and no request pending it does not wait: it exits 5 (see below).
#   --fail-fast  stop at the first failed check instead of waiting for the rest
#   --head SHA   the head the watch is for (full or abbreviated, 7 to 40 hex characters). While GitHub shows another head, no
#                check is evaluated or reported: the watch prints "waiting for the PR head to reach SHA7" and polls, and exits 7
#                after WATCH_HEAD_GRACE seconds (default 120). Without --head, the expected head is the local HEAD when the
#                local branch is the PR's head branch and HEAD equals origin/<branch> (pushed); otherwise none. This covers a
#                watch started right after a push, before GitHub has registered it. Once the head matches, the expectation ends.
# GitHub registers the checks of each workflow at its own time, so "nothing is pending" can describe a partial set. The required
# checks of the base branch (branch protection API; else the contexts in deploy/github/protect-main.sh; else unknown, which
# prints a warning and falls back to the checks seen, a set that may be partial) must all be present on the head, and passing,
# before the watch reports success. The progress line shows "required: N/M present". A check that is not required and fails still
# counts as a failure.
# The head is re-read on every poll, so a push while waiting restarts the wait on the new head, including the 120 s grace for
# checks to appear and the WATCH_REQUIRED_GRACE for required checks to appear (both count from the last head change, not from
# the start of the script). The final summary also prints the `earlier_failures:` line of pr-state.sh (red runs on earlier
# heads of the branch). For each failed check the last lines of its failed-step log are printed (LOG_LINES, default 40; the
# error is at the end of a log, not the start).
# Every gh read is tried up to 3 times (2 s, then 5 s apart; GH_RETRY_DELAYS="2 5" changes it); a poll whose reads all fail prints
# `error: <what was read>: <gh's first stderr line>`, and 5 such polls in a row end the watch with exit 2 (round 5 F8). For a failed
# check whose log cannot be read and whose job has no steps (it never started), the first annotation of its check run is printed
# (GitHub states there why). Reads that have a built-in fallback (required checks, quota,
# earlier failures) are retried too, then fall back without an error line.
# Exit codes: 0 every required check is present on the head and all checks passed (and the Copilot review of the head arrived);
# 1 a check failed; 2 usage or gh error; 3 timeout; 4 no checks appeared on the head within 120 s; 5 --copilot: no Copilot
# review of the head and no request pending for it within 120 s, so request one first with deploy/gh/pr-copilot.sh PR;
# 6 required checks still missing 600 s after the head changed with nothing left pending (the names are listed): a workflow did
# not start, or a job was renamed and the protection list is stale; 7 the expected head (--head, or the pushed local HEAD) did
# not show on the PR within 120 s: the push did not reach this PR, or GitHub is slow to register it; 8 the PR is a draft and CI
# skipped every job (nothing ran, so there is no result): dispatch it with deploy/gh/pr-ci.sh PR, then watch again. A ready PR
# whose heavy jobs are skipped (a PR into a spec branch) is normal and exits 0.
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pr_arg=""
timeout=1800
copilot=0
fail_fast=0
want=""
expected=""
expected_decided=0
for arg in "$@"; do
  if [ -n "$want" ]; then
    if [ "$want" = "--head" ]; then
      [[ $arg =~ ^[0-9a-fA-F]{7,40}$ ]] || die "--head needs a commit SHA of 7 to 40 hex characters, got '$arg'"
      expected=${arg,,}
      expected_decided=1
    else
      [[ $arg =~ ^[0-9]+$ ]] || die "$want needs a number of seconds, got '$arg'"
      timeout=$arg
    fi
    want=""
    continue
  fi
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    --timeout | --head) want=$arg ;;
    --copilot) copilot=1 ;;
    --fail-fast) fail_fast=1 ;;
    -*) die "unknown argument: $arg" ;;
    *)
      need_pr_number "$arg"
      pr_arg=$arg
      ;;
  esac
done
[ -z "$want" ] || die "$want needs a value"

interval=${WATCH_INTERVAL:-25}
log_lines=${LOG_LINES:-40}
grace=${WATCH_GRACE:-120}
req_grace=${WATCH_REQUIRED_GRACE:-600}
head_grace=${WATCH_HEAD_GRACE:-120}
[[ $head_grace =~ ^[0-9]+$ ]] || die "WATCH_HEAD_GRACE must be a number of seconds, got '$head_grace'"
[[ $req_grace =~ ^[0-9]+$ ]] || die "WATCH_REQUIRED_GRACE must be a number of seconds, got '$req_grace'"

gh_init
resolve_pr "$pr_arg"
require_pr

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

stamp() { date +%H:%M:%S; }

# show_failed_logs CHECKS: the tail of the failed-step log of each failed check
show_failed_logs() {
  local name note url run job re='/actions/runs/([0-9]+)(/job/([0-9]+))?'
  while IFS=$'\t' read -r name url; do
    echo "--- failed: $name  $url"
    if [[ $url =~ $re ]]; then
      run=${BASH_REMATCH[1]}
      job=${BASH_REMATCH[3]:-}
      if ! gh run view "$run" ${job:+--job "$job"} --log-failed >"$tmp" 2>&1; then
        # Round 5 F8: a job GitHub refused to start (no steps) has no log; its annotation says why (billing, quota, a runner
        # problem). A job that ran has steps and only has no log yet: its annotation is just "Process completed with exit code 1".
        note=""
        # Both reads retry like every other (Copilot on PR 29); quietly, since they only add detail to the failure.
        if [ -n "$job" ] &&
          [ "$(GH_QUIET=1 gh_get "reading job $job" gh api "repos/$REPO/actions/jobs/$job" --jq '.steps | length')" = "0" ]; then
          # The first line is cut in the shell, not with `| head -n 1`: under pipefail, head closing the pipe early made a
          # long message's read fail with SIGPIPE and the note was lost (a CI flake on PR 28).
          note=$(GH_QUIET=1 gh_get "reading the annotations of job $job" \
            gh api "repos/$REPO/check-runs/$job/annotations" --jq '[.[].message // empty][0] // empty') || note=""
          note=${note%%$'\n'*}
          note=${note:0:300}
        fi
        if [ -n "$note" ]; then
          echo "(no log; GitHub's annotation: $note)"
        else
          echo "(no log yet: $(head -n 1 "$tmp"))"
        fi
        continue
      fi
      # drop the job name column (the header names it), the BOM, ANSI colours and the per-line timestamp, then keep the tail
      LC_ALL=C sed -E 's/\xef\xbb\xbf//g; s/\x1b\[[0-9;]*m//g; s/^[^\t]*\t//; s/\t[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z /\t/' "$tmp" >"$tmp.clean"
      total=$(wc -l <"$tmp.clean")
      if [ "$total" -gt "$log_lines" ]; then
        echo "($((total - log_lines)) earlier lines omitted; full log: gh run view $run ${job:+--job $job }--log-failed)"
      fi
      tail -n "$log_lines" "$tmp.clean"
      rm -f "$tmp.clean"
    else
      echo "(not a GitHub Actions check; no log to fetch)"
    fi
  done < <(jq -r '.[] | select(.bucket == "fail") | [.name, .url] | @tsv' <<<"$1")
}

started=$SECONDS
head_since=$SECONDS
errors=0
last_head=""
last_line=""
wait_since=""
warned_local=0
echo "watching PR $PR on $REPO (timeout ${timeout}s, copilot=$copilot)"

while true; do
  elapsed=$((SECONDS - started))
  if ! fetch_pr 2>"$tmp"; then
    errors=$((errors + 1))
    echo "[$(stamp)] gh failed ($errors/5): $(head -n 1 "$tmp")" >&2
    [ "$errors" -lt 5 ] || die "gh failed 5 times in a row (last error above)"
  else
    errors=0
    head_sha=$(jq -r .headRefOid <<<"$PRJ")
    state=$(jq -r .state <<<"$PRJ")
    if [ "$expected_decided" -eq 0 ]; then
      # no --head: expect the local HEAD when it is pushed to the PR's own branch (decided once, on the first read). Fetch
      # the branch first: git's ref on GitHub moves with the push itself (only the PR's headRefOid lags), and a stale local
      # tracking ref must not make an older HEAD look pushed after someone else pushed to the PR.
      expected_decided=1
      pr_branch=$(jq -r .headRefName <<<"$PRJ")
      if [ "$(local_branch)" = "$pr_branch" ] && git fetch --quiet origin "$pr_branch" 2>/dev/null &&
        [ "$(git rev-parse HEAD)" = "$(git rev-parse --verify --quiet "refs/remotes/origin/$pr_branch" || true)" ]; then
        expected=$(git rev-parse HEAD)
      fi
    fi
    if [ -n "$expected" ]; then
      if [[ $head_sha == "$expected"* ]]; then
        expected=""
      else
        if [ -z "$wait_since" ]; then
          wait_since=$SECONDS
          echo "[$(stamp)] waiting for the PR head to reach ${expected:0:7} (GitHub shows ${head_sha:0:7})"
        fi
        if [ $((SECONDS - wait_since)) -ge "$head_grace" ]; then
          echo "the PR head did not reach ${expected:0:7} within ${head_grace}s (GitHub shows ${head_sha:0:7}); was the push to this PR's branch?" >&2
          exit 7
        fi
        if [ "$elapsed" -ge "$timeout" ]; then
          echo "TIMEOUT after ${elapsed}s: still waiting for the PR head to reach ${expected:0:7}"
          exit 3
        fi
        remaining=$((timeout - elapsed))
        sleep "$((remaining < interval ? remaining : interval))"
        continue
      fi
    fi
    if [ "$head_sha" != "$last_head" ]; then
      [ -z "$last_head" ] || echo "[$(stamp)] head changed: ${last_head:0:7} -> ${head_sha:0:7}"
      last_head=$head_sha
      head_since=$SECONDS
      if [ "$warned_local" -eq 0 ] && [ "$(local_branch)" = "$(jq -r .headRefName <<<"$PRJ")" ] &&
        [ "$(git rev-parse HEAD)" != "$head_sha" ]; then
        echo "note: local HEAD differs from the PR head (unpushed commits are not watched)" >&2
        warned_local=1
      fi
    fi
    since_head=$((SECONDS - head_since))
    [ "$state" = "OPEN" ] || [ "$last_line" != "" ] || echo "note: PR is $state; reporting the checks on its last head"

    checks=$(checks_of "$PRJ")
    read -r n_pass n_fail n_pend <<<"$(check_counts "$checks")"
    total=$((n_pass + n_fail + n_pend))
    required_load "$(jq -r .baseRefName <<<"$PRJ")"
    req_missing=""
    req_text="required: unknown, the set may be partial"
    if [ "$REQUIRED_SOURCE" != "none" ]; then
      read -r req_present req_total <<<"$(required_counts "$checks")"
      req_missing=$(required_missing "$checks")
      req_text="required: $req_present/$req_total present"
    fi
    line="head ${head_sha:0:7}: pass=$n_pass fail=$n_fail pending=$n_pend $req_text"
    if [ "$line" != "$last_line" ]; then
      echo "[$(stamp)] $line"
      last_line=$line
    fi

    checks_done=0
    if [ "$total" -eq 0 ]; then
      if [ "$since_head" -ge "$grace" ]; then
        echo "no checks reported for ${head_sha:0:7} after ${grace}s" >&2
        exit 4
      fi
    elif [ "$fail_fast" -eq 1 ] && [ "$n_fail" -gt 0 ]; then
      checks_done=1
    elif [ "$n_pend" -eq 0 ]; then
      if [ -z "$req_missing" ] && [ "$(jq -r .isDraft <<<"$PRJ")" != "true" ] && ci_unchecked &&
        [ "$since_head" -lt "$grace" ]; then
        : # a PR just marked ready still shows its draft's skipped checks: wait for the new runs to register
      elif [ -z "$req_missing" ]; then
        checks_done=1
      elif [ "$since_head" -ge "$req_grace" ]; then
        # nothing is running and a required check never appeared. A failed check is reported as the failure it is; otherwise
        # this is exit 6, never a success on a partial set.
        if [ "$n_fail" -gt 0 ]; then
          checks_done=1
        else
          echo
          echo "check table for ${head_sha:0:7}:"
          jq -r '.[] | [.bucket, .name, .raw] | @tsv' <<<"$checks" | awk -F'\t' '{printf "  %-8s %-24s %s\n", $1, $2, $3}'
          echo "RESULT: required checks missing on head ${head_sha:0:7} after ${since_head}s ($req_text): $req_missing" >&2
          exit 6
        fi
      fi
    fi
    # --fail-fast: a failed check ends the watch at once, whatever the Copilot review is doing.
    if [ "$fail_fast" -eq 1 ] && [ "$n_fail" -gt 0 ]; then
      break
    fi

    review_done=1
    review_line=""
    if [ "$copilot" -eq 1 ]; then
      review_done=0
      if timeline=$(timeline_json 2>"$tmp") && reviews=$(copilot_reviews_json 2>"$tmp"); then
        req=$(copilot_event "$timeline" request)
        review_line=$(jq -r --arg head "$head_sha" '[.[] | select(.commit_id == $head)] | last // empty
          | "copilot review \(.id) at \(.submitted_at) on \(.commit_id[0:7])"' <<<"$reviews")
        if [ -n "$review_line" ]; then
          review_done=1
        else
          # A request is pending when it is newer than every Copilot review (string compare of ISO 8601 UTC times).
          last_at=$(jq -r 'last.submitted_at // ""' <<<"$reviews")
          pending=0
          if [ -n "$req" ] && [[ "$req" > "$last_at" ]]; then pending=1; fi
          if [ "$pending" -eq 0 ] && [ "$since_head" -ge "$grace" ]; then
            echo "no Copilot review of head ${head_sha:0:7} and no review request pending for it on PR $PR; request one first with deploy/gh/pr-copilot.sh $PR" >&2
            exit 5
          fi
        fi
      else
        echo "[$(stamp)] gh failed while reading Copilot state: $(head -n 1 "$tmp")" >&2
      fi
    fi

    if [ "$checks_done" -eq 1 ] && [ "$review_done" -eq 1 ]; then
      break
    fi
  fi

  if [ "$elapsed" -ge "$timeout" ]; then
    echo "TIMEOUT after ${elapsed}s: ${last_line:-no state read yet}"
    [ -z "${req_missing:-}" ] || echo "required checks not reported yet: $req_missing"
    [ -z "${checks:-}" ] || jq -r '.[] | [.bucket, .name, .raw] | @tsv' <<<"$checks" | awk -F'\t' '{printf "  %-8s %-24s %s\n", $1, $2, $3}'
    [ "$copilot" -eq 0 ] || echo "copilot: ${review_line:-no review of the current head yet}"
    exit 3
  fi
  remaining=$((timeout - elapsed))
  sleep "$((remaining < interval ? remaining : interval))"
done

echo
echo "check table for ${head_sha:0:7}:"
jq -r '.[] | [.bucket, .name, .raw] | @tsv' <<<"$checks" | awk -F'\t' '{printf "  %-8s %-24s %s\n", $1, $2, $3}'
earlier_failures "$(jq -r .headRefName <<<"$PRJ")" "$head_sha"
[ "$copilot" -eq 0 ] || echo "copilot: ${review_line:-not waited for (a check failed)}"
if [ "$n_fail" -gt 0 ]; then
  echo
  show_failed_logs "$checks"
  echo
  echo "RESULT: FAILED head=${head_sha:0:7} $(names_of "$checks" fail)${req_missing:+ (required checks also missing: $req_missing)}"
  exit 1
fi
if [ "$n_pend" -gt 0 ]; then
  echo "RESULT: stopped with checks still pending (--fail-fast)"
  exit 1
fi
if [ -n "$req_missing" ]; then
  # unreachable by the loop above; kept so that no code path can report success on a partial set
  echo "RESULT: required checks missing on head ${head_sha:0:7}: $req_missing" >&2
  exit 6
fi
if ci_unchecked; then
  if [ "$(jq -r .isDraft <<<"$PRJ")" = "true" ]; then
    echo "RESULT: draft PR: CI skipped every job; dispatch it with deploy/gh/pr-ci.sh $PR, then watch again" >&2
  else
    echo "RESULT: no CI job ran on head ${head_sha:0:7} (ci or security only skipped); dispatch with deploy/gh/pr-ci.sh $PR" >&2
  fi
  exit 8
fi
echo "RESULT: passed head=${head_sha:0:7} pass=$n_pass $req_text"
