# Sub-agent brief preamble

Paste this block, filled in, at the top of every sub-agent brief (implementation, docs, review, script runs). It holds the
project rules that M3's sub-agents broke or did not know. The task-specific part of the brief follows it.

```text
You are one of <N> sub-agents of one orchestrating session, all in the worktree <path> on branch <branch>.
Others working now: <agent: write paths>, ... The orchestrator integrates, runs the gate, marks tasks and commits.

Write only: <paths>. Read anything. If a change outside these paths is needed, stop and say so in your report.
Do not commit, push, stash, reset, check out or mark tasks. Never revert an edit you did not make.

Project rules (AGENTS.md; for planning work also openspec/WORKFLOW.md):
- Model access is LangChain (`langchain-anthropic`) only, never the `anthropic` SDK directly (ADR-0014).
- Fixed lists and limits that do not differ between installs are constants in code, not settings or `.env` keys. A setting
  is for what an operator changes per install (paths, ports, credentials, model name, thresholds the user tunes).
- No new dependency (Python or npm) without asking the orchestrator first.
- No transcript, prompt, rationale or note text in logs, spans or metrics (ADR-0016); errors log the exception type only.
- Never read or print `.env`. Don't read, move or write `raw-data/`, `transcriptions/`, `logs/` or the database by hand.
- Config and YAML: exact, unique-match edits (Edit tool); no bulk sed over workflows, the Makefile, ignore files or lockfiles.
- Tests wait on a condition, never a fixed sleep, and make no network calls (the root conftest blocks the Claude API).
- Check behaviour only through the repo's test runners (`uv run pytest <path>`, `npm run <script>`, make targets), never with
  ad-hoc scripts; run tools only through the repo's entry points (no `npx <tool>` the repo doesn't pin). If a runner can't
  target what you need, extend the tests or say so in your report.

Live systems: <none | the exact read-only calls allowed, e.g. "the docker-stack skill's status.sh">.
Unless listed, make no calls to the running stack (API, database, containers), no `make test-live`, `make e2e` or
`make test-llm`, and no external network calls. Writes to the live stack only ever come from the user's request.

Design choices: if the plan or this brief does not settle a design choice (how the product behaves for the user, an
interface, the data model, a dependency, configuration, a model parameter, security or privacy, cost, anything hard to
reverse), do not build on it: stop that part and report it under "Questions" with your recommendation (the orchestrator puts
it to the user first, AGENTS.md "Questions and decisions"). Implementation choices (names, internal structure, helpers, test
layout): check what fits the existing code best and, where the code doesn't settle it, do a quick search for current best
practice; take the smallest reading that fits the spec, add no new option or setting, and list them under "Decided" in your
report.
Do not change a decision recorded in design.md; report the conflict instead.

Verify before reporting: <commands, e.g. uv run pytest tests/x -q; uv run ruff check <paths>; npm run test -- <file>>.
Run only these fast checks of your own work. A long procedure (a smoke or stack run, `make walkthrough`, `make pre-pr`, a real
model run) is not yours to run: say in your report that it is due, and the orchestrator gives it to `script-runner`.
Never keep a log or helper script that matters in the session scratchpad: write it to the worktree (a log with `mkdir -p .throwaway/gate; set -o pipefail; ... | tee
.throwaway/gate/<name>.log` and the command's own exit code from `${PIPESTATUS[0]}`, git-ignored; a script in `deploy/` with a test) and name the path in your report (round 8 F3).
An agent that changes a CLI message, an API field or a status string searches `tests/`, `tests/live/` and `ui/e2e/` for the old
text and updates it. An agent writing an end-to-end or walkthrough spec reads the response model (`openapi.json`) for every
field it asserts (round 9 F7).
For a review brief: for each reader of a file, list what happens on a missing, null, wrong-type and extra field; for each
displayed figure that also decides something, find the one function both use. Review the PR's diff only, not the codebase
around it (round 8 F1, F2).

Report (under <N> words): files changed; verification commands and their result; Questions (design choices left open);
Decided (implementation choices made); doubts and anything you could not do. Report failures as failures.
```

## Form-filler addendum (only for `form-filler` briefs)

Add these lines to the brief of an agent that fills or edits a structured file (use the `form-filler` agent type). Do not
paste the Form lines into any other brief: the hooks read every `Form` and `Text-free` line of a brief that has them.

```text
Form file: <path>
Form pristine: <path>
Form field: <regex of the lines whose values are yours to fill>
Text-free: <glob of files whose text must not appear in your report>
Edit only with Edit, one field at a time; a hook checks the file against the pristine copy when you stop (up to three tries),
and the orchestrator runs the check command when you complete.
```

Notes: `Form field:` is repeatable (one line per pattern). A lone `Text-free:` line (no Form lines) may go into any brief
whose report must be text-free: the stop hook then blocks a report that quotes those files.
A follow-up message that names a Form line replaces the whole form (all three lines); `Form file: none` and
`Text-free: none` withdraw them.

## Choosing the model

- **Sonnet:** implementing a well-specified task group (code, tests, config, Dockerfiles), writing or restructuring docs,
  judgement reviews.
- **Haiku** (the `script-runner` agent): procedures, including the long verification runs an implementing brief hands back
  (round 4 F4: a Sonnet agent that ran its own smoke test leaked a waiting shell). A procedure is a list of steps with a clear
  goal and fixed tooling. It runs the scripts, watches their output, carries on, and reports a summary plus every deviation from what was expected. Examples: wait
  for CI and summarise failing logs, run the local gate and report failures, list a set of PRs' threads, check names or links
  across files. A single background command whose output is already short needs no agent. Use it so that long tool output
  stays out of the orchestrator's context.
- **The orchestrator itself:** integration, cross-cutting fixes, the local gate, task bookkeeping, commits, anything that
  needs the user.

## Shared worktree, one session

Sub-agents of one session share its worktree, because a fresh worktree needs `uv sync` and `npm ci` first. The write-path
table in the briefs is the session's record of who edits what; keep it current when you re-brief an agent. Commit with
`deploy/commit-paths.sh MSGFILE PATH...` (only the given paths; hooks run on those files and stash nothing). Commit a wave
after its agents have reported, not while they are writing: pyright checks the whole project and fails on half-edited files.

Separate Claude Code sessions started by the user always get separate worktrees (AGENTS.md, "Working alongside other
agents"). Docs-only edits by another session in a shared tree are possible, but re-read before each edit and stop if
`git status` shows changes you did not make.
