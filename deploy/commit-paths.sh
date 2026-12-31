#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Commit exactly the given paths while other agents may still be editing the same worktree.
#
# The git pre-commit hook stashes every unstaged change before it runs, so a plain `git commit` hides the edits that other
# agents are making at that moment (and fails if they write while the stash is out). This script runs the same hooks on
# the given files only (`pre-commit run --files` does not stash), checks the message with the commit-msg hook, and then
# commits only PATH... (`git commit -- PATH...`, with --no-verify): anything else in the index or the worktree, staged by
# another agent or not, stays out of the commit and is listed at the end. If a hook rewrites a file (ruff --fix, ruff
# format), the fix is restaged and the hooks run once more. pyright checks the whole project: if it fails only on a file
# outside PATH..., another agent is mid-edit; wait for it to report and run this again.
#
# Every PATH is taken literally (GIT_LITERAL_PATHSPECS): no globs, no `:(...)` pathspec magic, so a name can never widen to
# other files. A directory still means every change below it: name files when another agent writes in the same directory.
#
# Every PATH must carry a change (an edit that did not land is refused, naming the path, before any hook runs and with nothing
# committed); a deletion already staged counts, and a directory counts when anything below it changed.
#
# The LAST line of output is always one result line, so `... 2>&1 | tail -1` shows the outcome: `commit-paths: committed <sha7>`
# on stdout, or `commit-paths: FAILED at <step>` on stderr, with step one of args, paths, hooks, commit-msg, commit.
# Exit codes: 0 committed; 2 usage error or unknown path; 1 any other failure.
#
# Usage: deploy/commit-paths.sh MSGFILE PATH...   (paths relative to the current directory, or absolute)
set -euo pipefail
export GIT_LITERAL_PATHSPECS=1

step=args
committed_sha=""
probe=""
finish() {
  local rc=$?
  trap - EXIT ERR
  [ -z "$probe" ] || rm -f "$probe"
  if [ -n "$committed_sha" ]; then
    [ "$rc" -eq 0 ] || echo "commit-paths: warning: reporting failed after the commit (exit $rc)" >&2
    echo "commit-paths: committed $committed_sha"
    exit 0
  else
    [ "$rc" -ne 0 ] || rc=1
    echo "commit-paths: FAILED at $step" >&2
  fi
  exit "$rc"
}
trap finish EXIT

if [ "$#" -lt 2 ]; then
  echo "usage: $0 MSGFILE PATH..." >&2
  exit 2
fi
step=paths
msg=$(realpath "$1")
shift

# Resolve every PATH against the caller's directory before moving to the repo root.
root=$(git rev-parse --show-toplevel)
paths=()
for p in "$@"; do
  paths+=("$(realpath -ms --relative-to="$root" "$p")") # -s: keep a symlink's own path, never its target
done
cd "$root"

# A path that is gone from the worktree and the index but is in HEAD is a deletion already staged (`git rm`); any other
# unknown path stops the script.
for p in "${paths[@]}"; do
  if ! { [ -e "$p" ] || [ -L "$p" ] || git ls-files --error-unmatch -- "$p" >/dev/null 2>&1 ||
    git cat-file -e "HEAD:$p" 2>/dev/null; }; then
    echo "commit-paths: unknown path '$p' (not in the worktree, the index or HEAD)" >&2
    exit 2
  fi
done
# Every named path must carry a change of its own: one that does not is an edit that did not land. Checked before anything is
# staged, so a refusal leaves the index exactly as it was for the other agents in this worktree.
# The check stages each path into a throwaway index built from HEAD, the same `git add -A` the commit uses, and asks whether
# that differs from HEAD. So it sees exactly what would be committed, whatever the real index holds (a staged edit restored in
# the working copy, a staged deletion recreated unchanged: PR 26 reviews).
missing=0
probe=$(mktemp) # removed by finish
for p in "${paths[@]}"; do
  rm -f "$probe"
  GIT_INDEX_FILE=$probe git read-tree HEAD
  if [ -e "$p" ] || [ -L "$p" ]; then
    GIT_INDEX_FILE=$probe git add -A -- "$p"
  elif git cat-file -e "HEAD:$p" 2>/dev/null; then
    GIT_INDEX_FILE=$probe git rm -r -q --cached -- "$p" # gone from the worktree: a deletion, staged or not
  fi
  if GIT_INDEX_FILE=$probe git diff --cached --quiet HEAD -- "$p"; then
    echo "commit-paths: no change in '$p' (a missed edit?)" >&2
    missing=1
  fi
done
rm -f "$probe"
[ "$missing" -eq 0 ] || exit 1
# Stage each path on its own, so one that cannot be added never leaves the others unstaged.
for p in "${paths[@]}"; do
  if [ -e "$p" ] || [ -L "$p" ] || git ls-files --error-unmatch -- "$p" >/dev/null 2>&1; then
    git add -A -- "$p"
  fi
done
# --no-renames: a rename inside PATH... is listed as its deletion and its addition, so both halves are committed.
mapfile -t changed < <(git diff --cached --no-renames --name-only --diff-filter=ACMDT -- "${paths[@]}")
if [ "${#changed[@]}" -eq 0 ]; then
  echo "commit-paths: nothing to commit for ${paths[*]}" >&2
  exit 1
fi
step=hooks
# Hooks run on files that exist; a deletion has nothing to check.
mapfile -t files < <(git diff --cached --no-renames --name-only --diff-filter=ACMT -- "${paths[@]}")
if [ "${#files[@]}" -gt 0 ] && ! uv run pre-commit run --files "${files[@]}"; then
  echo "commit-paths: a hook failed or rewrote files; restaging them and running the hooks again" >&2
  git add -- "${files[@]}"
  uv run pre-commit run --files "${files[@]}"
fi
step=commit-msg
uv run pre-commit run conventional-pre-commit --hook-stage commit-msg --commit-msg-filename "$msg" --files "$msg"
step=commit
[ "${#files[@]}" -eq 0 ] || git add -- "${files[@]}"
git commit -q --no-verify -F "$msg" -- "${changed[@]}"
committed_sha=$(git rev-parse --short HEAD)
step=report # the commit landed: a failure from here on still reports it (finish prefers committed_sha)
git log --oneline -1 || true

others=$(git status --porcelain --untracked-files=normal || true)
if [ -n "$others" ]; then
  echo "commit-paths: left as they are (not in this commit):"
  while IFS= read -r line; do echo "  $line"; done <<<"$others"
fi
