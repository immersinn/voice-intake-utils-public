Start Phase <N+1> (M<N+1>, <title>; tasks <ids>) of the OpenSpec change `<change>`.
<One line on where the phase sits in the change; for the last phase: it ends with the change archived and the spec branch
merged into `main` by squash, when the user says so.>

Read first, in order:

1. AGENTS.md (project rules), then openspec/WORKFLOW.md.
2. openspec/changes/<change>/HANDOFF.md, the handoff for this phase.
3. <Any doc the phase runs or changes, for example a runbook section.>
4. <Design decisions and resolved-decisions rows to read, in design.md; tasks <ids> in tasks.md.>

Follow the phase-lifecycle skill (Start: worktree ../<repo>-phase-<N+1> on phase/<change>/<N+1> from
origin/spec/<change> for the phase's records; draft PR after the first commit), then openspec-apply-change for the tasks.
<How the live stack is used, if at all; at the end, the handoff for the next phase, or section 6 (change close-out) for the
last phase.>

Constraints that matter here:

- <Writes to the live stack and who gives the go-ahead; what the user edits themselves (never read or print `.env`).>
- <Data that must never be read, printed or committed; ids and counts only in records.>
- <Decisions the user alone takes.>
- Never touch raw-data/, transcriptions/, logs/ or the database by hand; never down -v or compose-smoke on the live stack.
- Side items go on the branch being worked on; no extra branches or PRs.
- Review loops are capped at three rounds (AGENTS.md step 2); never touch the review-round counter. Each review leaves a
  committed record (deploy/review-record.py). Files you give me are Markdown links with absolute paths; links inside repo
  files are relative.
- Question rounds are files in the change's questions/ folder; the next round is <k>.
- Merge only when I say so. Commit with deploy/commit-paths.sh MSGFILE PATH...

If you have questions after reading the handoff, ask them; otherwise start with task <first id>.
