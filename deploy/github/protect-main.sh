#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Apply the branch protection policy (round-5 decisions, round-6 branching model) with the gh CLI.
#
# Usage: deploy/github/protect-main.sh [OWNER/REPO] [BRANCH]
#   Without arguments the repo is taken from the current checkout via gh and BRANCH is main.
#   Run it once for main and once for each spec/<change> integration branch.
#
# Requires: gh (authenticated with admin rights on the repo), and a public repository or GitHub Pro:
# GitHub returns HTTP 403 for branch protection on a private free-plan repository. Until then the
# pre-push hook (deploy/git-hooks/pre-push) is the local guard.
set -euo pipefail

if ! command -v gh >/dev/null 2>&1; then
  echo "error: gh CLI not found; install it from https://cli.github.com/" >&2
  exit 1
fi

if ! gh auth status >/dev/null 2>&1; then
  echo "error: gh is not authenticated; run 'gh auth login' first" >&2
  exit 1
fi

if [[ $# -ge 1 ]]; then
  REPO="$1"
else
  REPO="$(gh repo view --json nameWithOwner -q .nameWithOwner)"
fi

if [[ ! "$REPO" =~ ^[^/]+/[^/]+$ ]]; then
  echo "error: repo must be OWNER/REPO, got '$REPO'" >&2
  exit 1
fi

BRANCH="${2:-main}"
case "$BRANCH" in
  main|spec/*) ;;
  *) echo "error: BRANCH must be main or spec/<change>, got '${BRANCH}'" >&2; exit 1 ;;
esac
if ! gh api "repos/${REPO}/branches/${BRANCH}" >/dev/null 2>&1; then
  echo "error: branch '${BRANCH}' not found in ${REPO}" >&2
  exit 1
fi
echo "Applying branch protection to ${REPO}:${BRANCH} ..."

# The JSON body below is sent on stdin (--input -).
#
# enforce_admins is false on purpose: administrators may bypass the rules in an
# emergency only, and must state the reason in the pull request. Routine merges
# never bypass checks. Renovate auto-merge is allowed under the same rule: it
# merges only when every required check has passed.
#
# required_approving_review_count is 0: the single owner may self-merge once the
# checks pass. A pull request is still required, so direct pushes are blocked.
gh api -X PUT "repos/${REPO}/branches/${BRANCH}/protection" --input - <<'JSON' >/dev/null
{
  "required_status_checks": {
    "strict": true,
    "contexts": [
      "workflows-lint",
      "changes",
      "py-lint",
      "py-test",
      "ui-lint",
      "ui-test",
      "ui-build",
      "docker-build",
      "compose-smoke",
      "e2e",
      "secrets",
      "semgrep",
      "trivy-fs",
      "trivy-image"
    ]
  },
  "enforce_admins": false,
  "required_pull_request_reviews": {
    "required_approving_review_count": 0
  },
  "restrictions": null,
  "required_linear_history": true,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON

echo "Applied: ${BRANCH} requires a pull request, the status checks listed above (strict),"
echo "  0 approvals, linear history, resolved conversations, no force pushes, no deletions."
echo "  Direct pushes are blocked by the pull request rule; administrators are not enforced"
echo "  (emergency bypass only, state the reason in the PR)."
echo
echo "Reminder: the status-check names must match the job names in"
echo "  .github/workflows/ci.yml and .github/workflows/security.yml."
echo "  If a job is renamed, re-run this script or the merges will wait forever on a missing check."
