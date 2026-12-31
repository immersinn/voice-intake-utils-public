#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Print the branch, push and pull request state in key: value lines (read-only).
#   deploy/gh/pr-state.sh [PR]
# PR must be all digits (anything else is refused) and defaults to the pull request of the current branch. Run from the
# repository root (or any checkout of it).
# Keys: branch, sha, sync (vs the same branch on GitHub), dirty (uncommitted paths), review_rounds (the checked-out branch's
# code-review rounds used in the current window, `N of 3 in this window`, from `deploy/review-record.py rounds`, which only
# reads the counter; `unknown` when that fails, and pr-state does not fail for it; round 9 F2), pr, url, state, draft, base,
# pr_head_branch, pr_head_sha, local_is_pr_head, checks (counts for the PR head), failing, pending, required (how many of the
# base branch's required checks are present on the head, with the source of the list; a head is not green until it reads N/N and
# none is failing or pending), missing_required (names; only when some are missing), copilot_review (latest review: time, sha,
# on head or not), copilot_request (latest request: answered or pending), earlier_failures (failed workflow runs on earlier heads
# of the branch, since its newest earlier head on which every run was green: none, or `sha7 workflow/job[, ...]`; read each one and
# fix it or explain it before a hand-off), unresolved_threads. For a draft PR on which every check was SKIPPED (the workflows
# skip all jobs on a draft) an extra line `ci: skipped (draft; dispatch with deploy/gh/pr-ci.sh N)` follows `checks:`: nothing
# ran, so the head is not green.
# Every gh read, the current branch's PR lookup included, is tried up to 3 times (2 s, then 5 s apart; GH_RETRY_DELAYS="2 5" changes it). A read that still fails prints
# `error: <what was read>: <gh's first stderr line>` and exits 2 with the lines printed so far (round 5 F8); the exceptions are the
# reads that fall back by design (required checks, quota, earlier failures), which fall back after the last try. `pr: none` is
# printed only when GitHub says the branch has no pull request, never for a failed lookup.
# Exit codes: 0 printed; 2 usage or gh error. A branch without a pull request prints "pr: none" and exits 0.
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pr_arg=""
for arg in "$@"; do
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    -*) die "unknown argument: $arg" ;;
    *)
      need_pr_number "$arg"
      pr_arg=$arg
      ;;
  esac
done

gh_init

branch=$(local_branch)
sha=$(git rev-parse HEAD)
echo "branch: $branch"
echo "sha: $sha"
if [ "$branch" = "(detached)" ]; then
  echo "sync: detached"
else
  if remote=$(remote_sha "$branch"); then
    echo "sync: $(sync_state "$sha" "$remote")"
  else
    echo "sync: unknown (could not read the branch on GitHub)"
  fi
fi
echo "dirty: $(git status --porcelain | wc -l)"
# read-only; a failure (detached HEAD, unreadable counter) never fails pr-state
rounds=$(python3 -I "$(dirname "${BASH_SOURCE[0]}")/../review-record.py" rounds 2>/dev/null) || rounds=""
if [[ "$rounds" == review_rounds:* ]]; then echo "${rounds%%$'\n'*}"; else echo "review_rounds: unknown"; fi

resolve_pr "$pr_arg"
if [ -z "$PR" ]; then
  echo "pr: none"
  exit 0
fi
fetch_pr || exit 2 # lib.sh has printed why (round 5 F8)

head_sha=$(jq -r .headRefOid <<<"$PRJ")
head_branch=$(jq -r .headRefName <<<"$PRJ")
echo "pr: $PR"
echo "url: $(jq -r .url <<<"$PRJ")"
echo "state: $(jq -r .state <<<"$PRJ")"
echo "draft: $(jq -r .isDraft <<<"$PRJ")"
echo "base: $(jq -r .baseRefName <<<"$PRJ")"
echo "pr_head_branch: $head_branch"
echo "pr_head_sha: $head_sha"
if [ "$branch" = "$head_branch" ]; then
  [ "$sha" = "$head_sha" ] && echo "local_is_pr_head: yes" || echo "local_is_pr_head: no (this checkout differs from the PR head)"
else
  echo "local_is_pr_head: no (this checkout is on another branch)"
fi

checks=$(checks_of "$PRJ")
read -r n_pass n_fail n_pend <<<"$(check_counts "$checks")"
echo "checks: pass=$n_pass fail=$n_fail pending=$n_pend total=$((n_pass + n_fail + n_pend))"
if [ "$n_pend" -eq 0 ] && [ "$(jq -r .isDraft <<<"$PRJ")" = "true" ] && ci_unchecked; then
  echo "ci: skipped (draft; dispatch with deploy/gh/pr-ci.sh $PR)"
fi
[ "$n_fail" -eq 0 ] || echo "failing: $(names_of "$checks" fail)"
[ "$n_pend" -eq 0 ] || echo "pending: $(names_of "$checks" pending)"
required_load "$(jq -r .baseRefName <<<"$PRJ")"
if [ "$REQUIRED_SOURCE" = "none" ]; then
  echo "required: unknown (no list from branch protection or protect-main.sh; the checks seen may be partial)"
else
  read -r req_present req_total <<<"$(required_counts "$checks")"
  echo "required: $req_present/$req_total present (source: $REQUIRED_SOURCE)"
  req_missing=$(required_missing "$checks")
  [ -z "$req_missing" ] || echo "missing_required: $req_missing"
fi

reviews=$(copilot_reviews_json)
last=$(jq -r 'last // empty | "\(.submitted_at) sha=\(.commit_id[0:7])"' <<<"$reviews")
if [ -z "$last" ]; then
  echo "copilot_review: none"
else
  last_sha=$(jq -r 'last.commit_id' <<<"$reviews")
  on_head=no
  [ "$last_sha" = "$head_sha" ] && on_head=yes
  echo "copilot_review: $last on_head=$on_head"
fi
timeline=$(timeline_json)
req=$(copilot_event "$timeline" request)
if [ -z "$req" ]; then
  echo "copilot_request: none"
else
  last_at=$(jq -r 'last.submitted_at // ""' <<<"$reviews")
  if [[ -n "$last_at" && "$last_at" > "$req" ]]; then
    echo "copilot_request: $req answered"
  else
    work=$(copilot_event "$timeline" work)
    echo "copilot_request: $req pending (work_started: ${work:-no})"
  fi
fi

earlier_failures "$head_branch" "$head_sha"
echo "copilot_quota: $(copilot_quota)"
threads=$(threads_json) # a failed read exits 2 here instead of printing a wrong count (round 5 F8)
echo "unresolved_threads: $(jq '[.[] | select(.isResolved | not)] | length' <<<"$threads")"
