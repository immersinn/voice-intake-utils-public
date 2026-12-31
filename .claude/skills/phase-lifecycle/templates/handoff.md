# Handoff: start Phase <N+1> (milestone <N+1>, <title>) of `<change>`

Written <date> at the end of the Phase <N> session. Read `AGENTS.md` first; this file only adds what is not derivable from the
repo. Earlier handoffs are in git history under this path.

<!-- Write about the state after the gate PR merges and the close-out runs. Check every line against git, GitHub and the stack. -->
<!-- Every claim that something is tested names the test ids. Before the commit run `uv run pytest --collect-only -q <ids>`
     (live ids with `-m live`); an id that does not collect is a wrong claim (round 10 F3). -->

## State

- **Milestone <N> is done and gated** <date>: UAT in `questions/uat-m<N>.md`, results in `phase-<N>-uat-plan.md`, rounds folded
  in (design rows <a>–<b>). PR <n> merges by rebase when the user says so; close-out deletes `phase/<change>/<N>`.
- `docs/` status lines: <state>. ADRs run to <NNNN>.
- Accepted findings in `security/README.md` that expire during the next phase: <id, date>.
- The live stack: <checkout and branch, migration head, recordings and their states, anything pending for the user>.
  `pgdata` holds real data: never `make compose-smoke` or `down -v` on it without asking.
- Other sessions and changes: <worktree, branch, do-not-touch>.
- Backlog items related to the next phase: <items from `openspec/backlog.md`>.

## What Phase <N+1> is

<Task section(s) and ids, the design rows and specs to read first, the gate task.>

Gaps found while writing this handoff (settle them before or while starting the tasks):

- <gap: what, where (file:line), the decision or question it needs>

## What Phase <N> left for you

- <reusable patterns, suites, helpers, scripts; where they are>
- <lessons that are not yet in a skill or AGENTS.md>

## Branching

- Work in `../<repo>-phase-<N+1>` on `phase/<change>/<N+1>` from the spec branch (`phase-lifecycle`, Start).
- Next questions round number: **<k>**.

## Known rough edges

- <tooling or environment problems that still apply>
