---
name: phase-lifecycle
description: Run a phase (milestone) of an OpenSpec change from start to close-out - cutting the change's spec branch, worktree, push and draft PR, design decisions to the user, CI at hand-off points, the gate (automated UAT first, the UAT file, the gate record, docs flip), the handoff, the close-out after the merge and its retro. Use when work on a change starts (finishing its plan from a stub, or its first phase), when starting, gating, handing off or closing a phase or a change, when the user asks for a handoff mid-phase, or before handing UAT to the user.
---

A phase is `phase/<change>/<N>`, cut from `spec/<change>`, merged back by one PR at its gate (AGENTS.md, "Branching model").
This skill is the order of work around the tasks; `openspec-apply-change` does the tasks themselves, `github-pr` the push, CI
and review mechanics, `docker-stack` the live stack, `test-planning` the scenarios.

## 0. Change start (when work on the change starts)

A change starts when the user asks to work on it: usually finishing its plan from a stub, otherwise its first phase
(`openspec/WORKFLOW.md`, "Plans reach `main` or their spec branch"). Run these three steps then, before the first commit, and
again whenever you pick up a started change; each is safe to repeat. They are routine; don't ask first.

1. **Cut the spec branch if it does not exist.** After `git fetch`, if `origin/spec/<change>` is missing, create it from the newest
   `main` through the API (the pre-push hook refuses `spec/*`, and this needs no hook exception):
   `gh api repos/<o>/<r>/git/refs -f ref=refs/heads/spec/<change> -f sha=$(git rev-parse origin/main)`, then `git fetch origin`
   so `origin/spec/<change>` exists locally.
2. **Protect it, always:** `deploy/github/protect-main.sh <o>/<r> spec/<change>`. The script sets the policy with a PUT, so
   running it on a branch already protected changes nothing and repairs one that was cut but never protected.
3. **Route the work.**
   - Plan work: branch `chore/<change>/plan` from the spec branch in its own worktree, PR into the spec branch; when the branch,
     worktree or PR already exists (a resumed session), reuse it. If a plan PR
     for the change is still open into `main`, move it instead: `gh pr edit <n> --base spec/<change>`, then rebase its branch
     onto `origin/spec/<change>` and push with `--force-with-lease`.
   - Phase work: continue with section 1.

**If `main` moves under an active change** and the change needs the new code (another change merged something it builds on),
sync the spec branch once, as a routine step:

1. In a worktree: `git switch -c chore/<change>/sync-main origin/spec/<change> && git rebase origin/main`; `openspec validate`
   the change; `git diff --stat origin/main` must list no file outside those `git diff --stat origin/main...origin/spec/<change>`
   listed before the rebase (the change's files and any process chores merged into the spec branch). A file may drop out when
   `main` already carries the same change. Push that branch.
2. `deploy/github/sync-spec-branch.sh <o>/<r> <change> <synced sha>`: it lifts the spec branch's protection, moves the ref and
   restores the protection, even when the move fails, then checks both. Delete the chore branch. The script refuses any branch
   but `spec/*`; this is never done to `main`. Run the script, not the API calls inline: an inline chain of them was refused
   as undermining oversight (round 4 F6).
3. Every open branch cut from the spec branch (phase, plan and other chore branches) rebases onto the new spec branch
   (`github-pr`, push step 4).

## 1. Start

1. Read `HANDOFF.md` of the change and any open `questions/round-*.md` or `questions/retros/round-*.md`. Say what you understood and what is unclear.
2. Own worktree: `git fetch && git worktree add ../<repo>-phase-<N> -b phase/<change>/<N> origin/spec/<change>` (or the
   existing branch), then `uv sync --locked && (cd ui && npm ci)`. A chore worktree (`../<repo>-<topic>`) needs the same two
   installs before `make check`.
3. After the first task commit: push and open a **draft** PR at once (`github-pr`). Do not wait for the gate or ask first.

## 2. During the phase

- Tasks through `openspec-apply-change`, fanned out with the brief preamble in `.claude/skills/openspec-apply-change/brief.md`.
  Commit with `deploy/commit-paths.sh` once a wave's agents have reported.
- **Design decisions go to the user; implementation decisions are yours** (AGENTS.md, "Questions and decisions"). A design
  choice the plan does not settle goes to the user before anything builds on it, always as a round file written through
  `decision-round`, even for one question; chat only points to the file (round 9 F4). The answer is recorded as "(user, <date>)". An implementation choice is checked against the
  existing code and current best practice, then decided, recorded as "(agent, <date>)" and listed under **Decided for you**.
  Sub-agents report the choices they made; sort them the same way.
- New or changed behaviour found while building: **invoke** `test-planning` (the Skill tool; reading its file is not running it)
  and add the scenarios and test tasks. Invoke it too at the start of a task section that adds behaviour, before its tasks
  are fanned out (round 8 F6, Q3). `decision-round` stays as it was.
- CI at hand-off points (`github-pr`): before handing anything to the user, when a group of tasks is done, before a Copilot
  request, before saying "green". Fix a failure before the hand-off.
- Ideas outside the phase go to `openspec/backlog.md` with the date and source, not into the phase. So does a gap that one of
  the user's questions exposes, even when the answer in chat settles it for now (round 7 F9).
- Real data for a task (the live database, recordings, a comparison run) is named in the plan (the task or its spec). From a
  worktree the live Compose project is never started, stopped or run; the task runs on a copy of the data in a throwaway
  project (round 7 F8, user, 2026-12-11). Until the scratch-environment script exists (`openspec/backlog.md`), ask the user
  how to get that copy before a real-data task.
- If `git status` shows changes you did not make, stop and say so. Never stash, commit or revert another session's work.
- **After a rebase** onto a base with new rules, the `after_rebase.py` hook (`.claude/hooks/`) lists the process files the
  new base brought (`PROCESS_PATHS` in the script: `AGENTS.md`, `openspec/WORKFLOW.md`, skills, agents, hooks, settings,
  `deploy/gh/**`, the review-record and commit scripts, the `Makefile`, the pre-commit config). It watches the branch's
  merge-base with `origin/main` or `origin/spec/*`, so a GitHub-side update-branch shows up once the local branch matches the
  rewritten one (`github-pr`, push step 4). For a range of your own:
  `python3 -I .claude/hooks/after_rebase.py --old <old base> --new <new base>`. Apply every new rule, lens or gate step to
  the phase's existing work before the gate, and note it in the gate record
  (round 6 F3; phase 4's readers predated lens 11 and nothing swept them).

## 3. Gate

Work in this order; each step's output feeds the next.

1. Every task but the gate is `[x]`. `make pre-pr`, then `make compose-smoke`, `make test-e2e`, `make fresh-run` and `make walkthrough` (CI skips its heavy jobs
   on a PR into a spec branch; these are their local runs), `code-review` with the PR number (the review covers the PR's diff, not the whole codebase or unchanged planning files; round 8 F1) (and `ci-review` / `security-review` when
   the diff calls for them, AGENTS.md "Before opening a pull request"; `security-review` through a sub-agent briefed with this
   worktree and the base branch, since the built-in one reads the main checkout). Run the long gate commands with their output
   tee'd to a fixed git-ignored path in the worktree, `.throwaway/gate/<target>.log`, keeping make's own exit code (a bare `| tee` reports tee's): `mkdir -p .throwaway/gate; set -o pipefail; make pre-pr
   2>&1 | tee .throwaway/gate/pre-pr.log; echo "$(git rev-parse --short HEAD) exit=${PIPESTATUS[0]}" >> .throwaway/gate/pre-pr.log`,
   never into the session scratchpad, which a reboot or cleanup wipes (round 8 F3, user,
   2026-12-12). An agent that has not reported is checked there before the run is repeated. The full log is transient; the
   result (target, head SHA, exit code, failing checks) goes into the gate record, the artifact under the change. Helper
   scripts a later step needs live in the repo (`deploy/`, with a test) or are not kept. Each review leaves a checked record
   (`deploy/review-record.py`, AGENTS.md step 2); the gate record links them. Review loops stop at three rounds that still
   find important issues: ask the user before a fourth (AGENTS.md step 2). Push; CI green on the head.
2. **Automated UAT first.** With the user's go-ahead, move the live stack to the phase code (`docker-stack`, "Move the live stack
   to new code"). Run the read-only suites (`make test-live`, `make e2e`) and the scripted walkthrough on a throwaway stack
   (`make walkthrough`, from M4). The live suite runs no command that can write on the live stack; the tests that need one run
   on throwaway stacks only (`make fresh-run`, which CI's e2e job runs; the walkthrough runs no live suite) (round 10 F2, Q2). Every step a person would check by hand that a test can check is already a test. A suite that
   is new or changed in this phase has run three times locally before it joined CI (`test-planning`, lens 7).
3. Write the gate record `phase-<N>-uat-plan.md` from `templates/gate-plan.md`: stack state, suites and results, local gate,
   CI, reviews (links to the review records, not prose), open items.
4. Write `questions/uat-m<N>.md` from `templates/uat.md`. Judgement calls only: a step judges the change (is it right, clear,
   fast enough). Work the user does in normal use, such as deciding the review queue, is never a gate step (round 10 F4). Check the step order against the data: no step
   uses up what a later step needs (M3's step 2 drained the queue that step 3 needed). List what was already verified.
   Before handing a UAT, or any decision file, that shows the user data the agent may not read, run a text-free shape check of
   exactly what will be displayed: counts and lengths per field, empty values, entries holding separators, and the extremes.
   Fix anything unexpected first, and note the check in the gate record (round 5 F3). Also before handing files the user
   opens: check that every link in them resolves to an existing file, that links in repo files are relative (never an
   absolute `/home/...` path, which breaks in the user's preview; `.claude/skills/spec-review/check_md.py` checks both; round 9
   F5), and that generated file names hold none of the reserved
   characters `: * ? " < > | \ /`, spaces or control characters (editors read `:83:0` in a name as a line and column). Note
   this in the gate record too (round 6 F1). Give the user those files as Markdown links (AGENTS.md, "Reports").
5. Check CI once more, then hand the UAT to the user with the file path and one line per step. The files handed over are in the
   checkout the user reviews in, the main checkout (round 9 F1, Q1). The phase keeps working in its worktree. When the user
   says they are ready to do the UAT review, and not before, so as not to disrupt them: `git fetch`, then switch the main
   checkout to the phase branch's pushed head if its tree is clean and nothing runs from it. Git refuses one branch in two
   worktrees, so use `git switch --detach origin/phase/<change>/<N>`, and refresh it after later pushes. In a phase that moves
   the live stack, the runbook decides instead. Close-out puts the main checkout back (section 5, step 2). The report that
   hands the UAT over lists `HANDOFF.md` and `start-prompts/phase-<N+1>.md` as "still to write before the merge" when they
   are not written yet (round 9 F6).
6. Fold the answers. A defect in this phase's scope is fixed now, as a new task in this phase. Other follow-ups go to the next
   phase's tasks or the backlog; the user prefers closing a phase to growing it. Re-run the suites after the fixes.
7. Docs: invoke `architecture-docs-sync` (the Skill tool; reading its file is not running it), apply its gate checklist and
   flip the status lines. The gate record's `Docs:` line names the sha it ran at (round 10 F6).
8. Write the handoff (section 4) and the next phase's start prompt, `start-prompts/phase-<N+1>.md` in the change, from
   `templates/start-prompt.md`, and commit both on the phase branch (round 9 F6). Add a line for it to the change's `start-prompts/README.md`. The last phase writes no start prompt.
9. Reconcile the records: `tasks.md`, the gate record, the UAT file, the handoff and the PR body say the same thing. The
   handoff is written about the state after the merge, so here the gate task is checked and the gate record says "passed,
   pending the last Copilot round"; step 11 changes them only if a round finds something (round 7 F6). If the phase edited
   `design.md` or a spec, run `spec-review` on the change too (round 4 F9). Push.
10. Copilot rounds on that head (`github-pr`): code, docs, records and handoff are all in it. Marking the PR ready starts the
    first round (the user's Copilot setting), so mark it ready here, after `pr-copilot.sh --dry-run` passes. Later rounds go
    through `pr-copilot.sh`. A fix pushed in a round goes through CI again, and the records are reconciled again if it changes
    them. While Copilot is paused, ask the user before marking the PR ready.
11. The PR is mergeable when the last round has no material findings and CI is green on that same head. Push nothing after
    that; anything that has to change sends you back to step 9. Merge only when the user says so.

## 4. Handoff

By default each phase writes `HANDOFF.md` for the next one on its own phase branch, before the final review rounds (Gate,
step 8), so it reaches the spec branch with the phase and is reviewed with it. Use `templates/handoff.md`. Write it about the state after the merge and
close-out ("the phase 3 branch is deleted at close-out"), not about the moment of writing, and check every claim against the
repo, the stack and GitHub before committing. Each claim that something is tested names the test ids, and the check before the
commit runs `uv run pytest --collect-only -q <ids>` (live ids with `-m live`), so a claim like "already in tests/live/" is
checked against something (round 10 F3).

When the user asks for a handoff mid-phase, write a fuller one on the current branch: tasks in flight and their state,
uncommitted or unpushed work, open review threads, the stack's state, the next three steps, and anything waiting on the user.

## 5. Close-out (after the user says merge)

1. `gh pr merge <n> --rebase` (spec branches require linear history), then `git fetch --prune` so `origin/spec/<change>`
   has the merge.
2. Main checkout: switch to the spec branch only if its tree is clean (this also ends a detached review checkout of the
   phase branch, Gate step 5), then `git merge --ff-only origin/spec/<change>`.
3. Compare the trees: `git diff --quiet <branch> origin/spec/<change>` must succeed (a rebase merge rewrites the commits, so
   git does not see the branch as merged; equal trees show nothing is lost).
4. `git worktree remove ../<repo>-phase-<N>` (git refuses to delete a branch that a worktree still has checked out).
5. `git branch -D <branch>`, then `git push origin --delete <branch>`; `git fetch --prune`; confirm local and remote match.
6. Update the agent memory (phase state, next round number) and check the handoff still describes the result.
7. In a change with more phases, run the `phase-work-retro` skill (phase retro) for this phase. After the last phase, section 6
   runs the change retro, which covers that phase too.
8. Report: merge commit, what was deleted, the state of the main checkout and the live stack, the retro round, and what waits
   on the user.

## 6. Change close-out (spec branch into `main`, after the user says merge)

1. Every task is `[x]`, the change is archived (`openspec-archive-change`), CI is green on the spec→`main` PR and its threads
   are resolved. Expect a Copilot review of that PR: it sees the whole change at once, and on the initial change it found 7
   issues, 5 of them in earlier phases' code. Fix material findings on `chore/<change>/main-review` from the spec branch, PR into
   the spec branch (rebase merge when the user says so); the spec→`main` PR picks them up. Squash only once a round has no
   material findings.
2. `gh pr merge <n> --squash` with a subject naming the change and a body listing what it delivered (`github-pr`, Merging).
3. `deploy/github/protect-main.sh` for `main` if the change added or renamed a required check.
4. `git fetch --prune` (the squash happened on GitHub, so `origin/main` is stale until then), then in the main checkout
   `git switch main && git merge --ff-only origin/main`. `git diff --quiet origin/main origin/spec/<change>` must succeed
   (the squash lost nothing); stop and report if it does not, and delete nothing.
5. Only then delete the spec branch. Its protection forbids deletion and the pre-push hook refuses `spec/*`, so run
   `deploy/github/sync-spec-branch.sh --delete <o>/<r> <change>`: it drops the protection and deletes the ref through the API.
   Then delete it locally (`git branch -D`). Leave other changes' branches and worktrees alone. Lifting a spec branch's
   protection is fine for this; `main`'s is never lifted.
6. Run the `phase-work-retro` skill (change retro): for a single-phase change the detailed review, for a multi-phase change the
   lighter pass over the whole change plus the last phase's review (`openspec/WORKFLOW.md`, "Process retros").
7. Update the memory and report as in section 5.

## Reporting

Every report names the branch, the push and PR state and the CI state on the head (`deploy/gh/pr-state.sh`), lists the
implementation choices made under **Decided for you**, and ends with **Waiting on you:** (each file to answer with its full
path as a Markdown link, each go-ahead or decision, or "nothing"). Check a claim before making it. If a report turns out wrong, correct it in the next message and in the record it went into.