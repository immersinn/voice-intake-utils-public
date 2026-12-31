# VoiceIntake — Agent Guide

## What this project is

VoiceIntake is a local, single-user pipeline for voice notes recorded on a handheld recorder. It moves new recordings off the
device, transcribes them locally, sorts them into categories with an LLM, and lets a person review those categories in a web UI.
Downstream uses of the notes (issues, stories, articles) come later.

The initial scope, the OpenSpec change `add-voiceintake-initial-scope`, was delivered in gated milestones M0 to M4 and is archived
at `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/`; its `HANDOFF.md` is where the next work starts. The
requirements as built are in `openspec/specs/`, the next changes in `openspec/changes/`, and `docs/` describes the system as
built.

This file holds the rules every session needs. Procedures live in the skills (`.claude/skills/`); each section names its skill.
Planning and process rules (OpenSpec, question rounds, plan reviews, retros, skill use) are in `openspec/WORKFLOW.md`, which
loads when you work under `openspec/`.

## How agents should treat project tasks

VoiceIntake's job is to handle recordings, transcripts and categories with deterministic, tested code. A coding assistant working
on this repo is not part of that pipeline.

- **Use the tool, don't act as it.** If a user asks for something the project itself does (transfer recordings, transcribe,
  tag, review, re-tag), assume they want you to run the existing CLI command or API call that does it, unless they say otherwise.
  If no such command exists yet, say so; don't do the work by hand. Review decisions are the user's: never accept, change or
  discard a suggestion for them. When the user asks a second time for an operation the tool lacks, propose a small command for
  it (with a test) or a backlog entry instead of a third one-off script (round 6 F6).
- **Don't touch the recorder or pipeline data directly.** Unless the user explicitly asks, don't read, copy, move, rename or
  delete files on the recorder or in the pipeline's data folders (`raw-data/`, `transcriptions/`, `logs/`, the database). Only the
  project's code should change them.
- **Never delete or edit the review-round counter.** Files matching `$(git rev-parse --git-common-dir)/voiceintake/review-rounds*` (in a worktree `.git` is
  a file; the counter is in the main checkout's `.git`, shared by every worktree) are written only by `deploy/review-record.py`. Delete, edit or reset one only when the user
  asks for it and confirms the request when you ask back (user, 2026-12-05). Not to start a new count, not to clean up.
- **Calls to the running stack are coordinated.** Calls to the live stack's API, database or containers come from the user's
  request or from a skill's procedure (`docker-stack`); a sub-agent makes them only when its brief allows, and read-only. Anything
  that writes to the live stack, rebuilds it or migrates `pgdata` needs the user's go-ahead.
- **Testing new functionality is the exception.** When the user asks for help testing a new feature or process (often while
  writing its spec), you may run it, preferably against fixtures, a fake device directory or a throwaway stack, and only against
  real data if the user asks.
- **Routine steps need no question.** Pushing your own branch, opening and updating PRs, watching CI, cleaning up after a merge
  and the other steps the skills describe are done, not asked about. Act on a clear precedent (a step done the same way before)
  instead of asking again.
- **A blocked step takes the standard way round.** When a step you were told to do is blocked, take the platform's standard
  alternative that still meets the goal you were given, and say what you did. Don't add goals of your own (for example keeping
  every commit) and build around them. Never lift or loosen `main`'s branch protection, and never propose it (user,
  2026-11-23).

## Stack

- Python 3.14 (`uv`): FastAPI, SQLAlchemy 2 and Alembic on PostgreSQL, Typer for the `vi` CLI, a Postgres-backed job queue
  with worker threads.
- Transcription: Fluid Speech Pro (`FluidVoice-Labs/fluid-speech-pro-onnx`, a Parakeet-TDT 0.6B v3 fine-tune, pinned and
  baked into the `vi-worker` image) through sherpa-onnx on the CPU (ADR-0022, ADR-0006).
- Tagging: LangGraph around a chat model reached **only through LangChain** (`langchain-anthropic`), never the `anthropic` SDK
  directly (ADR-0014; ruff's banned-api rule refuses an `anthropic` import outside `tests/`, where the dev dependency serves
  schema checks and an offline client). Model `claude-haiku-5-5`.
- UI: React 19, Vite, TanStack Query and Router, Tailwind; Vitest and Playwright (system Chrome).
- Telemetry: OpenTelemetry to JSONL files, Jaeger behind a profile; no transcript, prompt or note text in any signal (ADR-0016).
- Runtime: Docker Compose (`deploy/compose.yaml`), a systemd user trigger for the recorder (`deploy/install-host.sh`).

## Current practices

### Planning

All planning goes through OpenSpec; `openspec/WORKFLOW.md` has how (artifacts, skills, validation, where a plan lands, question
rounds, plan reviews, retros). Don't write implementation code until the user asks for it (for example with `/opsx:apply`).

### Questions and decisions

**Design decisions go to the user.** A choice that is design in nature goes to the user with a recommendation and your
reasoning before anything builds on it, when the plan does not settle it. Design questions always go in a round file, even a single one,
written through `decision-round`; chat only points to the file (round 9 F4). Design in nature means: how the
product behaves for the user, an interface (API, CLI, UI, files), the data model, a dependency, configuration, a model
parameter, security or privacy, cost, or anything hard to reverse. Don't decide it silently, and don't let a sub-agent decide
it. Record each answer as a resolved-decisions row in the change's `design.md` with "(user, <date>)". After a multiple-choice
answer (AskUserQuestion), restate the choice in one line in your next message before building on it: a click can land on the
wrong option, and the user then corrects it at once (round 4 F7). A resolved-decisions row that states how code behaves names
the test that pins it, written in the same commit as the code (round 5 F2). When the user describes the plan in their own
terms and they differ from it (a step, an order, who does what), the reply states both versions and asks for confirmation of
the step; the answer becomes a design row (round 10 F4).

**Implementation decisions are the agent's.** For how something is built inside a settled design (structure, names, helpers,
test layout, which fixture), first (a) check what fits the existing code best and (b) do a quick search for current best
practice. Then decide, record it in `design.md` with "(agent, <date>)" when the change has one, and list it in your report
under **Decided for you**; the user vetoes by replying. If it is still unclear after (a) and (b), ask, with your reasoning so
far (user, 2026-11-23). Housekeeping and reviewer edge cases that need no change are not questions.

**Tooling internals are implementation decisions.** In developer and evaluation tools (`vi compare`, `deploy/`, hooks), error
handling, exit codes, stop and retry rules and the layout of output files are the agent's to decide. They go to the user only
when they change production behaviour or stored data, what a comparison measures or reports, spending beyond the agreed
budget, or privacy (round 7 F7; user, 2026-12-08: "why does it need my call? we're not changing anything about the current
tagging pipeline").

**Configuration or code.** A setting (`Settings`, `.env`, the D18 key table) is for what an operator changes per install: paths,
ports, credentials, the model name, thresholds the user tunes. Fixed lists, limits and names that are the same on every install
are constants in code (example: the reserved category names, design row 58).

### Documentation

`docs/` holds the living architecture documentation: conceptual, logical and physical architecture, data model, interfaces,
ADRs and a runbook. OpenSpec changes are deltas; `docs/` is the current state. Before reporting any implementation work complete,
run the materiality check in the `architecture-docs-sync` skill, update the docs it names, and put a one-line `Docs:` note in your
summary (what you updated, or why nothing was needed).

### Branches, pull requests and reviews

The `github-pr` skill has the mechanics (run `deploy/gh/pr-state.sh`, `pr-watch.sh`, `pr-copilot.sh`, `pr-threads.sh` directly;
the `make pr-*` targets are for humans); the `phase-lifecycle` skill has the order of work for a phase: start, gate, handoff,
close-out.

- **Push early.** Push the branch and open a draft PR after its first commit; don't hold it for the gate.
- **Catching up with a moved base** (`github-pr`, push step 4). Without a conflict GitHub's update-branch rebases the PR; with
  one, a squash-merged PR merges its base in, and a PR rebase-merged into a spec branch is rebased locally and pushed with
  `git push --force-with-lease`. The user authorised that force-push for your own phase and chore branches (2026-11-23),
  never for `main` or `spec/*`.
- **Reports.** Every report states the branch, push, PR and CI state, lists the implementation choices you made under
  **Decided for you**, and ends with **Waiting on you:** every file the user is to answer, every go-ahead or decision, or
  "nothing". Every file the user is to open or answer is given as a Markdown link with the absolute path (`[name](/abs/path)`),
  never in backticks, which the terminal does not open (round 6 F1). The files are in the checkout the user reviews in, the main
  checkout. The phase works in its worktree; when the user says they are ready for the UAT review (not before), the agent
  switches the main checkout to the phase branch's pushed head if its tree is clean and nothing runs from it
  (`git switch --detach origin/<phase branch>` after a fetch, since git refuses one branch in two worktrees), and puts it back
  at close-out. In a phase that moves the live stack the runbook decides (`phase-lifecycle`, Gate step 5; round 9 F1, Q1).
- **CI at hand-off points.** Check CI on the PR's head before handing anything to the user (UAT, a review), when a group of tasks
  is done, before a Copilot request and before saying "green". Fix a failure, including a flaky test, before the hand-off.
  CI runs in tiers to save Actions minutes (user, 2026-11-26; `docs/architecture/physical.md`, "CI and quality gates"): a draft
  PR runs nothing, so for a hand-off while the PR is a draft dispatch it with `deploy/gh/pr-ci.sh <n>`; a PR into a spec branch
  runs only the light jobs, and the heavy ones (images, compose smoke, end-to-end) run for PRs into `main`.
- **Copilot reviews** are requested when the code for the round is done, CI passes and no record is known to be stale. Material
  findings (a real defect, a data or privacy risk, a broken test or gate, records that disagree) are fixed with a regression test.
  A finding that says a check, gate or guard can pass when it should fail is material, never a nit (round 10 F2). A fix for a
  Copilot finding needs no local code-review round: `deploy/gh/pr-copilot.sh` counts the files changed since the last
  Copilot-reviewed commit as covered when that review left threads, every thread is resolved and the history since that commit
  is linear (no rebase, no merge of the base), and the next Copilot round reviews them (other work pushed after a Copilot round needs a record); each
  material fix has a regression test and CI is green. The fix addresses the issue but need not follow Copilot's suggestion
  exactly, and may cover more than the finding when it surfaces something else (round 9 F2, Q2, user, 2026-12-17). Others get a
  reply with the reason. A finding that seems at odds with the design or scope goes to the user, not into a silent fix.
- **Copilot paused.** Copilot is paused while the account's premium-request quota is used up (`deploy/gh/pr-state.sh` reads
  `copilot_quota: exhausted (resets <date>)`; `pr-copilot.sh` refuses then, and when the quota cannot be read) or while the
  user says so. While paused, request none and skip the gate's Copilot steps: a PR is marked ready and merged on CI green, `make pre-pr` (`make check` for a chore) and the `code-review` skill, and
  the PR body and gate record say `Copilot: skipped (paused)`. Only the user lifts the pause; ask before resuming (`github-pr`).
- **Merge only when the user says so.** A phase or chore PR into a spec branch: `gh pr merge <n> --rebase` (linear history).
  A spec branch into `main`: **squash**, `gh pr merge <n> --squash`, one commit per change (user, 2026-11-22; GitHub cannot
  rebase-merge a PR of more than 100 commits, and the phase history stays in the phase PRs). A chore or planning-only PR into
  `main`: squash too. `phase-lifecycle` section 6 has the change close-out.
- **Protections.** `main`'s branch protection is never lifted or loosened. A spec branch's protection may be lifted for a
  documented step (deleting the branch at close-out, a sync with `main`) and is restored right after.
- **UAT is automated first.** Every check a test can do is a test (`make test-live`, `make e2e`, the walkthrough on a throwaway
  stack); the UAT file the user gets holds judgement calls only.

### Before opening a pull request

Every pull request is the agent's own reviewed work. Before opening one (or marking a draft ready):

1. Run `make check` (ruff including the `S` security rules, format, pyright, tests with coverage, eslint, Vitest, actionlint,
   gitleaks, `trivy fs`). Changed lines need 95 % coverage and the package total may not drop; a `# pragma: no cover` needs a reason. It runs the local subset of CI; Semgrep runs in CI only. At a phase gate (the PR from `phase/<change>/<N>` into the spec branch) run
   `make pre-pr` instead, which adds `make images` and `make trivy-image`. Then also run `make compose-smoke`, `make test-e2e`, `make fresh-run` and `make walkthrough` (throwaway
   projects; separate targets, not part of `pre-pr`): CI skips its heavy jobs on a PR into a spec branch, and these are their
   local runs. Then Semgrep is the only check left to CI. Fix what it finds; do not open a PR
   with a known red check.
2. Run the `code-review` skill on the diff and address its findings. Give it the PR number, the branch or file paths, never a
   bare commit: a commit target reviewed nothing and read like a pass (round 4 F5, round 6 F5). Each review we run
   (`code-review`, `security-review`, `ci-review`) leaves a record: `python3 -I deploy/review-record.py new <kind> <target>`
   (kind `code-review`, `security-review` or `ci-review`; target a PR number, branch or paths; a PreToolUse hook refuses a
   commit as a `code-review` target). The agent that ran the review fills Files reviewed, Findings and Verdict;
   `deploy/review-record.py check <file>` must pass; the record is committed. A missing, empty, `pending` or `not-run` record
   means the review did not run. Records live in `openspec/changes/<change>/reviews/` (else `openspec/reviews/`) and are
   archived with the change (`github-pr` has the template and the later-round form). If the diff touches `.github/workflows/**`, the Makefile,
   `deploy/*.Dockerfile`, `.devcontainer/`, `.pre-commit-config.yaml` or `deploy/github/protect-main.sh`, also run the `ci-review` skill (cross-file consistency
   that actionlint cannot check: trigger scope, required-check names, pinned tool versions, exit codes).

   **Review loops are capped at three rounds** (user, 2026-12-05; PR 30 ran 33). Brief every review with this severity:
   *important* is a defect in behaviour, data, privacy or a gate in the code as it stands; wording, the risk of a future edit
   and tighter tests are *nits*, and nits alone never start another round. Nits found by the round that ends the loop are not
   fixed on the branch: they go to the next phase's handoff or to the backlog, and the review record says where (round 7
   Q1). After three rounds that still find important
   issues, stop and ask the user, with the findings per round, whether they cluster in one component, and the open findings;
   the options are merge with the rest as known limits, simplify the design, or continue. Findings that cluster in one
   component two rounds running mean propose a simpler design (a design decision, so the user's), not another patch.
   `deploy/review-record.py` enforces the cap with a per-branch counter in `$(git rev-parse --git-common-dir)/voiceintake/review-rounds.json`:
   `new code-review` counts the round when it writes the record (a skeleton made with wrong paths still uses a round; `check`
   does not count). A round that follows a passing round (its checked record says `Verdict: pass`) starts a new window of
   three, so the cap stops three rounds in a row that find important issues (round 10 F1, Q1). After the cap it refuses until it is given `--user-ok "<the user's answer and date>"`, which
   is refused before the cap. `deploy/gh/pr-state.sh` prints `review_rounds: <used> of 3 in this window`; when the window is used
   up, the report that asks the user to mark a PR ready or merge it says any further local round needs their OK past the cap and
   asks for it in the same message (round 9 F2). The record keeps that as `Approved:`, and the approval starts a new window of three rounds. Never touch the counter file (above).
3. Run the `architecture-docs-sync` materiality check (see Documentation above).
4. If the diff touches the API, the CLI, file handling, the device mount, secrets or dependencies, also run the `security-review` skill.
   From a worktree, run it through a sub-agent briefed with the worktree path and the base branch: the built-in skill diffs the
   folder the session started in, which is the main checkout, and reviews an empty diff there (round 4 F5). It leaves a
   record too (step 2).
5. Any accepted finding goes in the tool's own ignore file with a reason and an expiry of at most 30 days (`.trivyignore.yaml`
   `expired_at`, `nosemgrep: <rule> -- <reason>`, `# noqa: S### -- <reason>`), indexed in `security/README.md`. Never suppress a
   rule without a reason.
6. Write the PR description from the template: what changed, which tasks it closes, the `Docs:` line, and the review and scan results.

A planning-only PR takes lighter checks instead of steps 1 to 4. `openspec/WORKFLOW.md` ("Plans reach `main` or their spec
branch") defines it and lists them.

**Branching model.** A change not started yet (a stub or a proposal nobody works on) reaches `main` through a planning-only PR.
When work on the change starts, finishing its plan included, its one integration branch, `spec/<change>`, is cut from `main`
(`phase-lifecycle`, "Change start"), and every PR of the change goes into it. Each phase (milestone)
gets a branch from it, `phase/<change>/<N>`, where the task-section commits land. When a phase
is complete and its gate passes, a pull request merges the phase branch into the spec branch; the phase PR also carries the
`HANDOFF.md` for the next phase. Work that is not a phase (process, tooling) goes on `chore/<topic>` with its own PR, from the
spec branch inside a change and from `main` between changes; a stub or side item found during a phase goes on the phase branch,
with no extra branch or PR (round 9 F1; user, 2026-12-14: "everything goes where we are currently working. Don't overcomplicate
things"). `main` receives planning-only PRs for changes not yet started, chore PRs between changes, and
one squash-merged pull request per change when every task in the spec is done and the change is archived. Never push to `main` or to a `spec/*` branch directly,
not even for a one-line fix: the pre-push hook refuses it. A new scaffold (a fresh repository, a new workflow file, a new CI job) is pushed to a throwaway
branch and gets one full CI run before it is merged anywhere or an integration branch is cut from it. Phase 0 went straight to
`main` and CI then revealed three bootstrap failures there. Commits follow conventional commits with package-name scopes
(`feat(transfer): …`). One PR per phase into the spec branch; `main`
takes only green, reviewed PRs. The merge policy and tool list are in design D19 of the initial change.

### Repository conventions

- Data directories are **git-kept but content-ignored**: `raw-data/`, `transcriptions/`, `logs/`, `backups/`, `comparisons/` and any local
  model cache each contain a committed `.gitkeep`, and `.gitignore` ignores everything else inside them. The one tracked data file is
  `raw-data/manifest.csv`, the off-database copy of the recording-ID to original-name mapping; commit it after a backfill or transfer changes it (it lists original file names only; never in a public repository or fork); the audio next to it stays ignored.
- Secrets live in `.env` (ignored); `.env.example` is committed. Never print, cat or echo `.env`.
- Generated artefacts (database volumes, dumps, coverage, `ui/dist`, `node_modules`) are never committed.
- Editing config and YAML: use the Edit tool (or an equivalent exact, unique-match replacement that writes nothing on a miss). No
  bulk sed/regex rewrites of workflows, Makefiles, ignore files or lockfiles; after editing a workflow run `make workflows` before
  committing. Earlier bulk edits in this repo duplicated a workflow trigger, matched the wrong occurrence and wiped a file.
- **Tests and tools only through the repo's runners.** Check behaviour with the standard test runners (`make` targets,
  `uv run pytest <path>`, `npm run <script>`), never with ad-hoc scripts or one-off commands, and run tools only through the
  repo's entry points (`make`, `uv run`, `npm run`, `npx --no-install` for a package in `ui/package.json`). Never fetch a tool
  the repo doesn't pin: `npx prettier` once restyled five files. If a runner can't target what you need, extend it (a test, a
  marker, a make variable) or ask (user, 2026-11-23). Don't run a repo-wide fixer while a background job runs the repo's
  scripts.

### Running the stack

To start, inspect, exercise or stop the Docker Compose stack, query its database read-only, or move it to new code for a UAT,
use the `docker-stack` skill (`make compose-up`, `make compose-down`; `down -v` destroys the database volume; `make compose-smoke` and the other
throwaway stacks run as their own Compose projects and never touch it). `pgdata` holds the user's real data: never reset it without asking.

### Implementing with sub-agents

Any work with two or more independent units (implementation tasks, doc updates, skill edits, reviews) is fanned out by default,
without the user having to ask each time: partition pending tasks by disjoint write paths, delegate each unit to a right-sized
sub-agent, and keep the orchestrating session for integration, the local gate, task bookkeeping and commits.

- Every brief starts with the preamble in `.claude/skills/openspec-apply-change/brief.md` (write paths, project rules,
  live-system limits, design choices to report). The `openspec-apply-change` skill (step 7) has the rest.
- Sonnet implements and reviews. Haiku, through the `script-runner` agent (`.claude/agents/script-runner.md`), runs procedures:
  a list of steps with a clear goal and fixed tooling (run the scripts, watch their output, carry on), reporting back a summary
  and every deviation from what was expected. Examples: after a push, wait for CI and summarise any failing logs; run the local
  gate and report the failures; gather a retro's evidence. A single background command whose output is already a short
  summary (`pr-watch.sh`) needs no agent.
- Sub-agents of one session share its worktree. Commit with `deploy/commit-paths.sh MSGFILE PATH...` after a wave has reported:
  it commits only the given paths and never stashes another agent's edits. Name the paths; never take them from `git status`,
  which also lists the user's files in progress (a round's answers were once swept into an unrelated commit).

### Working alongside other agents

Several agents may edit the same planning files. Re-read a file right before editing it, keep edits targeted, and don't revert
changes you didn't make. Point out anything that looks inconsistent instead.

A change to files that link to each other (review files and their clips, a file and its attachments) runs in an order that keeps
them valid: write the new targets, relink, check every link, then remove the old targets. Check it before you report (round 6 F1).

One session, one worktree. Sessions that make commits (a phase, a fix-up, a docs sync) each work in their own `git worktree`
on their own branch, never in a checkout another session may be using: a shared tree lets one session's `git checkout` switch
the branch under the other and merges both sets of edits into one index. The `phase-lifecycle` skill (Start) has the commands.
If `git status` shows files you did not touch, stop and say so instead of committing around them, and never stash them.
