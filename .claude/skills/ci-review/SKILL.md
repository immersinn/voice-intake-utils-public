---
name: ci-review
description: Review CI and tooling changes for cross-file and judgement problems that actionlint cannot see. Use when a diff touches .github/workflows/**, Makefile, deploy/*.Dockerfile, .devcontainer/, deploy/github/protect-main.sh or .pre-commit-config.yaml, and before opening a PR that does.
---

Most CI breakages in this repository came from two files disagreeing, not from a syntax error. Run the mechanical checks first,
then walk the checklist on the diff.

## Already covered, do not repeat

- **actionlint** (pinned 1.7.12; `make workflows`, CI job `workflows-lint`): workflow syntax, `${{ }}` expressions, action
  inputs, runner labels, shellcheck on `run:` steps.
- **`deploy/ci-consistency.py`** (same two entry points): gitleaks, trivy, actionlint, Node and Python versions agree across
  Makefile, workflows, dev container, Dockerfiles, `.node-version`, `.python-version` and `.pre-commit-config.yaml`; the
  `contexts` list in `protect-main.sh` and the README's required-check sentence both equal the job ids of `ci.yml` and
  `security.yml` (jobs guarded by `event_name == 'schedule'` excluded).

## Checklist (judgement)

- **Trigger scope:** `push` branches versus `pull_request` are intended; steps that only make sense on schedule or dispatch are
  guarded by `if:`, and a job that is skipped is not a required check.
- **New or renamed job:** added to `protect-main.sh` and to the required-check sentence in the README (the script checks both);
  any other prose that lists jobs (runbook, physical.md table) is updated by hand.
- **Exit codes:** shell loops and pipes do not mask failures (`|| exit 1`, `set -o pipefail`, no `cmd | tee` swallowing a status).
- **Non-blocking steps:** `continue-on-error` and `exit-code: "0"` appear only on report steps, never on a gate.
- **Ignore flags:** `--ignore-unfixed`, severity, scanners and ignore files are the same in the Makefile target and the workflow
  step for the same scan.
- **Step summaries:** anything written to `$GITHUB_STEP_SUMMARY` is labelled informational and cannot fail the job.
- **Permissions:** top-level `permissions:` is minimal (`contents: read`); a job widens it only for what it needs (`issues: write`).
- **Downloads:** every downloaded binary is checksum-verified against the release's published checksums.
- **Pins:** Docker images and actions use an exact released tag that exists; verify with `gh api repos/<o>/<r>/releases/tags/<tag>`
  or `curl -fsI` on the release URL before trusting it. No `latest`, no moving major tags for tools.
- **Caches:** cache keys and `scope=` values are distinct per image or lockfile; no cache shared across unrelated builds.
- **History:** `fetch-depth: 0` wherever history is read (gitleaks over history, diff-cover against the base branch).
- **Local parity:** the Makefile target and the CI job for the same check run the same tool with the same flags; a CI change
  without the matching Makefile change (or the reverse) is a finding.
- **Dev container:** pins the same tool versions as CI (the script checks the ARGs; check any new tool is installed there too).

## How to run

- `make workflows` runs actionlint (local binary or pinned Docker image) and then the consistency script.
- `python3 deploy/ci-consistency.py` runs only the consistency checks (`--root DIR` points it at another tree).
- `actionlint .github/workflows/ci.yml` checks a single file.
- `gh run view <run-id> --log-failed` shows the failing step logs of a red job so you can reproduce it locally.
