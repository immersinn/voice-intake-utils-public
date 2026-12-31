# Gate M<N> (task <gate id>): automated checks, results and follow-ups

**Gate M<N> <open | passed <date>>** (<user sign-off on UAT; CI green on `<sha>`; Copilot round <k>: <result>>).

Related: `tasks.md` task <gate id> · Human part: `questions/uat-m<N>.md` · PR <n> (`phase/<change>/<N>` → spec branch)

This file holds the part of gate M<N> that does not need the user: how the stack was brought to the M<N> code, what the
automated suites checked and with what result, the CI and review results, and what is still open.

## 1. Stack on the M<N> code (<date>)

- <checkout and branch; images built from `<sha>`; migrations applied (`alembic_version`); `.env` changes and recreated services>

## 2. Automated checks

| Suite | Result | What it covers |
| --- | --- | --- |
| `make test-live` | <passed / skipped / deselected> | <what> |
| `make e2e` | <passed / skipped> | <what> |
| `make walkthrough` (from M4) | <passed> | <the scripted UAT steps> |

## 3. Local gate and CI

- `make pre-pr` (at `<sha>`): <result>.
- CI on PR <n> (at `<sha>`): <result>.

## 4. Reviews

- Review records (`deploy/review-record.py`, checked): <links to each `code-review`, `security-review` and `ci-review` record
  under `reviews/`, one per run, with its verdict>.
- Copilot rounds: <round: findings, commits>.
- Link and file-name check of the files handed to the user (Gate step 4): <result>.
- Docs: architecture-docs-sync invoked at <sha>; <what changed or why nothing>. Required: the gate record is not complete
  without it (round 10 F6).
- New process rules applied after a rebase (`after_rebase.py`): <rules and what they were applied to, or "none">.
- Hooks (first session that uses them): <form-filler hooks fired: yes / no>.

## 5. UAT outcome and open items

- <what the user found, what became a task here, what went to the next phase or the backlog>
