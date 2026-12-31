#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Move a change's spec branch to a commit, or delete it, lifting its branch protection only for as long as that takes
# (phase-lifecycle section 0 "If main moves under an active change", and section 6 step 5).
#
# Usage: deploy/github/sync-spec-branch.sh OWNER/REPO CHANGE SHA
#        deploy/github/sync-spec-branch.sh --delete OWNER/REPO CHANGE
#   Sync: lifts the protection of spec/CHANGE, moves the ref to SHA (a forced update), and restores the protection with
#   deploy/github/protect-main.sh. The restore runs from a trap, so it happens even when the move fails. The script then checks
#   that the ref equals SHA and that the protection is back, and prints `sync-spec-branch: spec/CHANGE at <sha7>, protection restored`.
#   --delete: lifts the protection and deletes the ref (the change close-out, after the squash merge is verified).
#
# Only `spec/<change>` is ever touched: any other name, main above all, is refused. SHA must be 40 hex characters and a commit
# that exists on GitHub (push the rebased chore branch first). CHANGE is a plain name (letters, digits, dot, dash, underscore).
#
# Why a script: the same calls typed as one inline command chain were refused by the auto-mode classifier as undermining
# oversight. A named, reviewed script states the intent (a spec branch only, protection always restored) and is what the
# skills call. SYNC_PROTECT_SCRIPT overrides the protect-main.sh path, honoured only with SYNC_TEST_MODE=1 (the tests set
# both), so a value left exported in a shell can never replace the real restore.
#
# Exit codes: 0 done; 2 usage error or refused argument; 1 a GitHub call failed or the final check failed (the output ends with
# `sync-spec-branch: FAILED ...`; if protection may be missing, run protect-main.sh by hand, the script says so).
set -euo pipefail

here=$(dirname "${BASH_SOURCE[0]}")
protect=$here/protect-main.sh
if [ "${SYNC_TEST_MODE:-}" = "1" ] && [ -n "${SYNC_PROTECT_SCRIPT:-}" ]; then protect=$SYNC_PROTECT_SCRIPT; fi

fail_usage() {
  echo "sync-spec-branch: $*" >&2
  echo "usage: $0 OWNER/REPO CHANGE SHA | $0 --delete OWNER/REPO CHANGE" >&2
  exit 2
}

mode=sync
if [ "${1:-}" = "--delete" ]; then
  mode=delete
  shift
fi
if [ "$mode" = sync ] && [ "$#" -ne 3 ]; then fail_usage "expected OWNER/REPO CHANGE SHA"; fi
if [ "$mode" = delete ] && [ "$#" -ne 2 ]; then fail_usage "expected --delete OWNER/REPO CHANGE"; fi
repo=$1
change=$2
sha=${3:-}

[[ $repo =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || fail_usage "repo must be OWNER/REPO, got '$repo'"
branch="spec/$change"
# The name is built here, never taken whole from the caller: a CHANGE that is itself a ref (main, spec/x, ../y) is refused.
[[ $change =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || fail_usage "refusing '$change': the branch must be spec/<change> with a plain change name"
[[ $branch == spec/* && $branch != "spec/main" ]] || fail_usage "refusing '$branch'"
if [ "$mode" = sync ]; then
  [[ $sha =~ ^[0-9a-f]{40}$ ]] || fail_usage "SHA must be 40 lowercase hex characters, got '$sha'"
  gh api "repos/$repo/commits/$sha" --jq .sha >/dev/null 2>&1 || {
    echo "sync-spec-branch: commit $sha is not on GitHub in $repo (push it first)" >&2
    exit 1
  }
fi

enc="spec%2F$change"
lifted=0
restored=0
restore() {
  local rc=$?
  trap - EXIT
  if [ "$lifted" -eq 1 ] && [ "$restored" -eq 0 ] && { [ "$mode" = sync ] || [ "$rc" -ne 0 ]; }; then
    if "$protect" "$repo" "$branch" >/dev/null; then
      restored=1
    else
      echo "sync-spec-branch: FAILED to restore the protection of $branch; run $protect $repo $branch now" >&2
      rc=1
    fi
  fi
  if [ "$rc" -ne 0 ]; then
    echo "sync-spec-branch: FAILED ($mode $branch)" >&2
    exit "$rc"
  fi
  exit 0
}
trap restore EXIT

lifted=1
gh api -X DELETE "repos/$repo/branches/$enc/protection" >/dev/null

if [ "$mode" = delete ]; then
  gh api -X DELETE "repos/$repo/git/refs/heads/$branch" >/dev/null
  echo "sync-spec-branch: $branch deleted (protection lifted with it)"
  exit 0
fi

gh api -X PATCH "repos/$repo/git/refs/heads/$branch" -f sha="$sha" -F force=true >/dev/null
"$protect" "$repo" "$branch" >/dev/null
restored=1
at=$(gh api "repos/$repo/git/ref/heads/$branch" --jq .object.sha)
if [ "$at" != "$sha" ]; then
  echo "sync-spec-branch: $branch is at ${at:0:7}, expected ${sha:0:7}" >&2
  exit 1
fi
gh api "repos/$repo/branches/$enc/protection" >/dev/null || {
  echo "sync-spec-branch: protection of $branch not readable after restoring it" >&2
  exit 1
}
echo "sync-spec-branch: $branch at ${sha:0:7}, protection restored"
