#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Publish a built snapshot as one new commit on `main` of the public repository (never a force push).
#
# Refuses when the public repository has any workflow run: Actions must stay off there (its deploy key cannot read the
# setting, so the public run count stands in for it), and when that count cannot be read. An unchanged snapshot makes no commit.
#
# Usage: deploy/publish/push-snapshot.sh TREE SOURCE_SHA OWNER/REPO [REMOTE_URL]
#   REMOTE_URL defaults to git@github.com:OWNER/REPO.git (tests pass a local bare repository).
# Needs `gh` (GH_TOKEN) for the run count and git access to the remote (GIT_SSH_COMMAND with the deploy key).
set -euo pipefail

die() { echo "push-snapshot: $*" >&2; exit 1; }

[ $# -ge 3 ] && [ $# -le 4 ] || die "usage: push-snapshot.sh TREE SOURCE_SHA OWNER/REPO [REMOTE_URL]"
tree=$1 sha=$2 repo=$3 remote=${4:-git@github.com:$3.git}
[ -f "$tree/LICENSE" ] || die "'$tree' is not a snapshot (no LICENSE)"
[[ $sha =~ ^[0-9a-f]{40}$ ]] || die "SOURCE_SHA must be a full commit id"

runs=$(gh api "repos/$repo/actions/runs" --jq .total_count) || die "cannot read the workflow runs of $repo; nothing pushed"
[[ $runs =~ ^[0-9]+$ ]] || die "no run count from $repo; nothing pushed"
[ "$runs" = 0 ] || die "$repo has $runs workflow run(s): turn GitHub Actions off in its settings; nothing pushed"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
git clone --quiet "$remote" "$work/repo"
cd "$work/repo"
git symbolic-ref HEAD refs/heads/main
# Start from an empty tree, so a file that is no longer selected is deleted in public too.
git rm -r --quiet --ignore-unmatch . >/dev/null
cd - >/dev/null
cp -R "$tree/." "$work/repo/"
cd "$work/repo"
git add --all --force # the snapshot's own .gitignore must not drop a selected file
if git diff --cached --quiet; then
  echo "push-snapshot: no change, nothing pushed"
  exit 0
fi
bot="github-actions[bot]"
mail="41898282+github-actions[bot]@users.noreply.github.com"
TZ=UTC git -c user.name="$bot" -c user.email="$mail" -c commit.gpgsign=false -c core.hooksPath=/dev/null \
  commit --quiet -m "Publish ${sha:0:7}"
git -c core.hooksPath=/dev/null push --quiet origin HEAD:refs/heads/main
echo "push-snapshot: published ${sha:0:7} to $repo as $(git rev-parse --short HEAD)"
