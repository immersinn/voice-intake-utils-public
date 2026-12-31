#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Dispatch CI (ci.yml and security.yml) on the pull request's head branch. WRITES to GitHub (unless --dry-run).
#   deploy/gh/pr-ci.sh [PR] [--full] [--dry-run]
# PR must be all digits (anything else is refused) and defaults to the pull request of the current branch; run it from the
# checkout of that PR's branch.
# Why it exists: the workflows skip every job on a draft pull request (user, 2026-11-26), so a draft has no CI result. For a
# hand-off while the PR is a draft, this runs `gh workflow run ci.yml --ref BRANCH` and the same for security.yml; the runs attach
# their checks to the head commit, where they outrank the skipped ones. Without --full only the light jobs run.
#   --full     also pass `-f full=true`, which adds the heavy jobs (docker-build, compose-smoke, e2e, trivy-image; about 35
#              runner-minutes). Use it when the heavy jobs matter before a PR into main.
#   --dry-run  run the checks and print what would be dispatched; send nothing
# The script refuses unless the PR is open and this checkout is the PR head with nothing unpushed (the dispatch runs the pushed
# head, so unpushed work would go untested). Next step after it: `deploy/gh/pr-watch.sh PR --head SHA` (background).
# It then prints the Actions URL of each run it dispatched (found with `gh run list --workflow WF --branch BRANCH --event
# workflow_dispatch --json databaseId,url,createdAt,headSha`: a run on the head sha that was not in the list before the dispatch,
# polled up to PRCI_URL_TRIES times, default 5, PRCI_URL_DELAY seconds apart, default 2); a URL not found prints the command to find
# it and leaves the exit status as it was. Those runs do not show in the PR's checks list, so use the URLs (or pr-watch.sh) to follow them.
# After dispatching it waits (up to 120 s) until both runs are registered on the head, so a pr-watch.sh started next cannot read
# the draft's skipped checks as the final state (PR 27 review).
# gh reads are tried up to 3 times (lib.sh gh_get); one that still fails prints `error: <what>: <gh message>` and exits 2 (round 5 F8).
# Exit codes: 0 dispatched and registered (or --dry-run would proceed); 1 refused; 2 usage or gh error; 3 dispatched but the runs
# were not visible within 120 s (check `gh run list --branch BRANCH --event workflow_dispatch` before dispatching again).
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pr_arg=""
dry=0
full=0
for arg in "$@"; do
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    --dry-run) dry=1 ;;
    --full) full=1 ;;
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
    refuse "local HEAD is not the PR head ($sync); push first"
  fi
fi

if [ "$problems" -gt 0 ]; then
  echo "REFUSED: $problems problem(s). Nothing was dispatched."
  exit 1
fi

fullargs=()
[ "$full" -eq 0 ] || fullargs=(-f full=true)
mode=light
[ "$full" -eq 0 ] || mode="full (heavy jobs included)"
if [ "$dry" -eq 1 ]; then
  for wf in ci.yml security.yml; do
    echo "dry-run: would run: gh workflow run $wf --ref $head_branch ${fullargs[*]}"
  done
  echo "Nothing was sent."
  exit 0
fi
dispatch_count() {
  # retried like every read (Copilot on PR 29); -1 after the last failure, as before
  GH_QUIET=1 gh_get "counting the dispatched runs" gh run list --branch "$head_branch" --commit "$head_sha" \
    --event workflow_dispatch --limit 50 --json databaseId --jq length || echo -1
}
before=$(dispatch_count)
run_ids() { # run_ids WF: databaseIds of the workflow_dispatch runs of WF on the branch, as one sorted line each
  GH_QUIET=1 gh_get "listing the runs of $1" gh run list --workflow "$1" --branch "$head_branch" --event workflow_dispatch \
    --limit 50 --json databaseId,url,createdAt,headSha --jq '.[].databaseId' | sort || true
}
declare -A known_ids
for wf in ci.yml security.yml; do
  known_ids[$wf]=$(run_ids "$wf")
  gh workflow run "$wf" --ref "$head_branch" ${fullargs[@]+"${fullargs[@]}"} >/dev/null
  echo "dispatched $wf on $head_branch ($mode)"
done
if [ "$before" -lt 0 ]; then
  echo "[warn]   could not list the runs; give them a minute to register before watching"
else
  registered=no
  for _ in $(seq 1 "${PRCI_WAIT_TRIES:-24}"); do # 24 tries 5 s apart; the tests lower it
    if [ "$(dispatch_count)" -ge $((before + 2)) ]; then
      registered=yes
      break
    fi
    sleep 5
  done
  if [ "$registered" = "no" ]; then
    echo "dispatched, but the runs were not visible on ${head_sha:0:7} after 120 s" >&2
    exit 3
  fi
  echo "both runs are registered on ${head_sha:0:7}"
fi
# the Actions URL of each dispatched run: on the head sha, not listed before the dispatch (ids, so no clock skew)
for wf in ci.yml security.yml; do
  url=""
  for _ in $(seq 1 "${PRCI_URL_TRIES:-5}"); do
    runs=$(GH_QUIET=1 gh_get "listing the runs of $wf" gh run list --workflow "$wf" --branch "$head_branch" \
      --event workflow_dispatch --limit 50 --json databaseId,url,createdAt,headSha) || runs="[]"
    url=$(jq -r --arg sha "$head_sha" --arg known "${known_ids[$wf]}" '
      ($known | split("\n") | map(select(. != ""))) as $old
      | [.[] | select(.headSha == $sha and ((.databaseId | tostring) as $id | $old | index($id) | not))]
      | sort_by(.createdAt) | last | .url // ""' <<<"$runs") || url=""
    [ -z "$url" ] || break
    sleep "${PRCI_URL_DELAY:-2}"
  done
  if [ -n "$url" ]; then
    echo "run $wf: $url"
  else
    echo "[warn]   could not find the URL of the $wf run; find it with: gh run list --workflow $wf --branch $head_branch --event workflow_dispatch"
  fi
done
echo "These runs do not show in the PR's checks list; follow them at the URLs above or with pr-watch.sh."
echo "Next: deploy/gh/pr-watch.sh $PR --head ${head_sha:0:7} (background)"
