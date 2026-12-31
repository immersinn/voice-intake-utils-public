#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Request a Copilot review of the pull request, after checking that the PR is ready for one. WRITES to GitHub (unless --dry-run).
#   deploy/gh/pr-copilot.sh [PR] [--dry-run]
# PR must be all digits (anything else is refused) and defaults to the pull request of the current branch; run it from the
# checkout of that PR's branch.
# Request a review only when the code is done, CI passes and the records (tasks.md, gate record, PR body) are not known to be
# stale. The script refuses unless: the PR is open; this checkout is the PR head with nothing unpushed; every REQUIRED check of
# the base branch is present on the head (branch protection API, else the contexts in deploy/github/protect-main.sh; if neither
# can be read it warns that the set may be partial) and every check on the head has finished green; no earlier request is still
# waiting for its review; Copilot has not already reviewed this head; and the account's Copilot premium-request quota is not
# used up (copilot_quota in lib.sh; "unknown" refuses too, so ask the user before requesting by hand); and a checked
# code-review record covers the head (deploy/review-record.py covers --base <the PR's base commit, read from GitHub>: every
# file the PR changes is in the Diff files of a committed record that passes `check`, made on this head or an earlier one
# with the file unchanged since; round 6 F5 and Q1). For a second or later round the review is of the files changed since
# the last Copilot review: `deploy/review-record.py new code-review PATH... --since <that commit>`. Exception (round 9 Q2): when
# Copilot has already reviewed an earlier commit of this PR, that review left threads, none is unresolved and that commit is
# still an ancestor of the head with no merge commit since (not after a rebase or a merge of the base), the files changed since that
# commit count as covered without a record (they were changed in reply to Copilot, and the next Copilot round reviews them);
# the output names them. Files unchanged since that commit still need a record, and an unresolved thread, an unreadable thread
# list or no earlier Copilot review leaves the rule as before.
# Then it POSTs to .../requested_reviewers with the bot login (`gh pr edit --add-reviewer @copilot` silently does nothing) and
# confirms through the issue timeline (review_requested / copilot_work_started). The PR's requested_reviewers field reads back
# empty even on success, so do not use it to check. The review takes 5 to 10 minutes: wait with
# `deploy/gh/pr-watch.sh PR --copilot` in the background, then read it with deploy/gh/pr-threads.sh.
# gh reads are tried up to 3 times (lib.sh gh_get); one that still fails prints `error: <what>: <gh message>` and exits 2 (round 5 F8).
# Exit codes: 0 requested and confirmed (or --dry-run would proceed); 1 refused; 2 usage or gh error; 3 sent but not yet
# visible on the timeline (re-check with deploy/gh/pr-state.sh before saying it failed).
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pr_arg=""
dry=0
for arg in "$@"; do
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    --dry-run) dry=1 ;;
    -*) die "unknown argument: $arg" ;;
    *)
      need_pr_number "$arg"
      pr_arg=$arg
      ;;
  esac
done

gh_init
resolve_pr "$pr_arg"
require_pr
fetch_pr || exit 2 # lib.sh has printed why (round 5 F8)

head_sha=$(jq -r .headRefOid <<<"$PRJ")
head_branch=$(jq -r .headRefName <<<"$PRJ")
state=$(jq -r .state <<<"$PRJ")
echo "PR $PR ($state, draft=$(jq -r .isDraft <<<"$PRJ")) head ${head_sha:0:7} on $head_branch"

problems=0
ok() { echo "[ok]     $*"; }
refuse() {
  echo "[REFUSE] $*"
  problems=$((problems + 1))
}

if [ "$state" = "OPEN" ]; then ok "the PR is open"; else refuse "the PR is $state"; fi

branch=$(local_branch)
if [ "$branch" != "$head_branch" ]; then
  refuse "this checkout is on '$branch', not the PR branch '$head_branch'; run from the PR's worktree so unpushed commits can be checked"
else
  sync=$(sync_state "$(git rev-parse HEAD)" "$head_sha")
  if [ "$sync" = "in-sync" ]; then
    ok "nothing unpushed: local HEAD is the PR head"
  else
    refuse "local HEAD is not the PR head ($sync); push first and wait for CI on the new head"
  fi
  dirty=$(git status --porcelain | wc -l)
  if [ "$dirty" -gt 0 ]; then
    echo "[warn]   $dirty uncommitted paths in this checkout; Copilot reviews the pushed head only"
  fi
fi

checks=$(checks_of "$PRJ")
read -r n_pass n_fail n_pend <<<"$(check_counts "$checks")"
required_load "$(jq -r .baseRefName <<<"$PRJ")"
req_missing=""
req_text="required checks unknown, the set may be partial"
if [ "$REQUIRED_SOURCE" != "none" ]; then
  read -r req_present req_total <<<"$(required_counts "$checks")"
  req_missing=$(required_missing "$checks")
  req_text="required: $req_present/$req_total present"
fi
miss_note=${req_missing:+"; required checks not reported yet: $req_missing"}
if [ $((n_pass + n_fail + n_pend)) -eq 0 ]; then
  refuse "no checks reported for the head yet; wait with deploy/gh/pr-watch.sh $PR"
elif [ "$n_pend" -gt 0 ]; then
  refuse "$n_pend checks still running ($(names_of "$checks" pending))$miss_note; wait with deploy/gh/pr-watch.sh $PR"
elif [ "$n_fail" -gt 0 ]; then
  refuse "$n_fail checks failed ($(names_of "$checks" fail))$miss_note; fix them first"
elif [ -n "$req_missing" ]; then
  refuse "required checks not reported on the head yet: $req_missing; wait with deploy/gh/pr-watch.sh $PR"
elif ci_unchecked; then
  refuse "no CI job ran on the head for ci or security (a draft skips every job), so nothing has been checked; dispatch it with deploy/gh/pr-ci.sh $PR and wait for green"
elif [ "$REQUIRED_SOURCE" = "none" ]; then
  echo "[warn]   all $n_pass checks seen on the head passed, but the required set is unknown and may be partial"
else
  ok "all $n_pass checks on the head passed ($req_text)"
fi

timeline=$(timeline_json)
reviews=$(copilot_reviews_json)
req=$(copilot_event "$timeline" request)
last_at=$(jq -r 'last.submitted_at // ""' <<<"$reviews")
if [ -n "$req" ] && [[ "$req" > "$last_at" ]]; then
  refuse "a request from $req is still waiting for its review; wait with deploy/gh/pr-watch.sh $PR --copilot"
elif [ "$(jq -r 'last.commit_id // ""' <<<"$reviews")" = "$head_sha" ]; then
  refuse "Copilot already reviewed this head ($last_at); push fixes before asking again"
else
  ok "no request in flight and no review of this head yet"
fi

quota=$(copilot_quota)
case "$quota" in
  ok) ok "Copilot premium-request quota available" ;;
  exhausted*) refuse "Copilot premium-request quota is used up, $quota: Copilot is paused (AGENTS.md, \"Copilot paused\")" ;;
  *) refuse "could not read the Copilot quota (gh api copilot_internal/user); ask the user before requesting a review" ;;
esac

local_head=$(git rev-parse --short HEAD)
# the PR's base commit as GitHub has it, not the local origin/<base>, which may be stale
base_sha=$(gh_get "reading the base of PR $PR" gh api "repos/$REPO/pulls/$PR" --jq .base.sha) || base_sha=""
review_hint="run the code-review skill on the PR (for a second or later round, on the files changed since the last Copilot review: --since <that commit>), record it with deploy/review-record.py new and check, commit the record, push, then retry (github-pr, round 6 F5/Q1)"
if [ -z "$base_sha" ]; then
  refuse "could not read the PR's base commit (gh api repos/$REPO/pulls/$PR)"
else
  if ! git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
    git fetch --quiet origin "refs/heads/$(jq -r .baseRefName <<<"$PRJ")" 2>/dev/null || true # never an option
  fi
  if ! git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
    refuse "fetch origin: the PR's base commit is not in this clone"
  else
    cover_rc=0
    cover_args=(--base "$base_sha")
    # Files changed since the last Copilot-reviewed commit count as covered only when that review left threads (there was
    # something to fix), every thread is resolved, and that commit is still an ancestor of the head (after a rebase the
    # diff would also hold the base's changes), with no merge commit in between (a merge of the base brings its changes too).
    # Other work pushed after a Copilot round needs a --since record.
    prev_sha=$(jq -r 'last.commit_id // ""' <<<"$reviews")
    prev_id=$(jq -r 'last.id // ""' <<<"$reviews")
    if [ -n "$prev_sha" ] && [ -n "$prev_id" ] && [ "$prev_sha" != "$head_sha" ] &&
      git cat-file -e "${prev_sha}^{commit}" 2>/dev/null && git merge-base --is-ancestor "$prev_sha" HEAD 2>/dev/null &&
      merges=$(git rev-list --merges "$prev_sha..HEAD" 2>/dev/null) && [ -z "$merges" ]; then
      if threads=$(threads_json 2>/dev/null) &&
        [ "$(jq '[.[] | select(.isResolved | not)] | length' <<<"$threads")" -eq 0 ] &&
        [ "$(jq --argjson id "$prev_id" '[.[] | select(.comments.nodes[0].pullRequestReview.databaseId? == $id)] | length' <<<"$threads")" -gt 0 ]; then
        cover_args+=(--copilot-reviewed "$prev_sha")
      fi
    fi
    cover=$(python3 -I "$(dirname "${BASH_SOURCE[0]}")/../review-record.py" covers "${cover_args[@]}" 2>&1) || cover_rc=$?
    cover=${cover//$'\n'/; }
    if [ "$cover_rc" -eq 0 ]; then
      ok "$cover"
    elif [ "$cover_rc" -eq 1 ]; then
      refuse "no checked code-review record covers head $local_head ($cover); $review_hint"
    else
      refuse "deploy/review-record.py covers failed (exit $cover_rc): $cover"
    fi
  fi
fi

echo
echo "Reminder: request only when the code is done, CI passes and no record is known to be stale (tasks.md, gate record, PR body)."
if [ "$problems" -gt 0 ]; then
  echo "REFUSED: $problems problem(s). Nothing was sent."
  exit 1
fi
endpoint="repos/$REPO/pulls/$PR/requested_reviewers"
if [ "$dry" -eq 1 ]; then
  echo "dry-run: would POST $endpoint with reviewers[]=$COPILOT_REVIEWER, then confirm on the issue timeline. Nothing was sent."
  exit 0
fi

# the newest request or work-started event before the POST: a confirmation is any later event
before=$(jq -r '[.[] | select(.event == "review_requested" or .event == "copilot_work_started") | .created_at] | max // ""' <<<"$timeline")
gh api -X POST "$endpoint" -f "reviewers[]=$COPILOT_REVIEWER" >/dev/null
echo "POSTed the request; checking the timeline"
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  # the request is already sent: an unreadable timeline is "not yet visible" (exit 3), not a failed request (round 5 F8)
  timeline=$(timeline_json) || {
    echo "sent, but the timeline could not be read (see the error above). Re-check with deploy/gh/pr-state.sh $PR (copilot_request) before saying it failed." >&2
    exit 3
  }
  now=$(jq -r --arg re "$COPILOT_LOGIN_RE" --arg before "$before" '
    [.[] | select((.event == "review_requested" and ((.requested_reviewer.login // "") | test($re))) or .event == "copilot_work_started")
         | select(.created_at > $before) | "\(.event) \(.created_at)"] | join("; ")' <<<"$timeline")
  if [ -n "$now" ]; then
    echo "confirmed on the timeline: $now"
    echo "The review takes 5 to 10 minutes. Wait: deploy/gh/pr-watch.sh $PR --copilot (background), then deploy/gh/pr-threads.sh $PR"
    exit 0
  fi
  [ "$attempt" -eq 10 ] || sleep 3
done
echo "sent, but no review_requested or copilot_work_started event after 30 s. Re-check with deploy/gh/pr-state.sh $PR (copilot_request) before saying it failed." >&2
exit 3
