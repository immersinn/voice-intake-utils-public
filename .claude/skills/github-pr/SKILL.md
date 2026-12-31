---
name: github-pr
description: Push a branch, open or update a pull request, check CI, run Copilot review rounds, answer and resolve review threads, and merge when told. Use when pushing a phase or chore branch, opening or marking a PR ready, checking whether CI is green, requesting a Copilot review, working through review threads, or when the user says to merge.
allowed-tools: Bash(deploy/gh/pr-state.sh:*), Bash(deploy/gh/pr-watch.sh:*), Bash(deploy/gh/pr-threads.sh:*)
---

Pushes, pull requests, CI and Copilot rounds run through the scripts in `deploy/gh/`. Run the scripts directly, from the repo
root, in the PR's own worktree, and type them exactly as below (the `allowed-tools` grant matches the command text). The PR number
is optional and defaults to the current branch's PR; each script refuses anything that is not all digits.

The `make pr-*` targets (`pr-state`, `pr-watch`, `pr-copilot`, `pr-threads`, with `PR=` and `PR_ARGS=`) wrap the same scripts for
humans. They are not pre-approved and agents do not use them: a `make` grant would also match extra goals and flags
(`make pr-state pr-copilot`, `make pr-state -f other.mk`) and the `PR` value, so it cannot be limited to read-only commands.

| Command | Does | Writes to GitHub |
| --- | --- | --- |
| `deploy/gh/pr-state.sh 9` | branch, push, PR, checks, required checks present, Copilot, thread counts as `key: value` | no |
| `deploy/gh/pr-watch.sh 9 [--copilot]` | waits for every required check to be present and finished on the current head (and for a Copilot review of that head) | no |
| `deploy/gh/pr-threads.sh 9 [--all]` | open threads and the "previously missed" findings | no |
| `deploy/gh/pr-copilot.sh 9 [--dry-run]` | requests a Copilot review after safety checks, confirms on the timeline | yes |
| `deploy/gh/pr-reply.sh 9 COMMENT_ID BODY_FILE --resolve THREAD_ID` | replies, resolves the thread | yes |

Only the three read-only scripts (`pr-state.sh`, `pr-watch.sh`, `pr-threads.sh`) are pre-approved. `gh pr create`, `ready`, `comment`,
`merge`, `pr-copilot.sh`, `pr-reply.sh` and every `make` target are not. Claude Code checks each part of a compound command on its
own, so `;` or `&&` after a pre-approved script does not ride on its grant.

## Push and open the PR early

1. After the first commit on a phase or chore branch: `git push -u origin <branch>`, then
   `gh pr create --draft --base <the branch it was cut from> --title "<conventional title>" --body-file <file>`, with the body
   written from `.github/pull_request_template.md`. Do not wait for the gate and do not ask first.
2. Keep pushing. At the gate, after the records agree, `gh pr ready <n>`.
3. Never push to `main` or `spec/*`; the pre-push hook refuses.
4. **Catching up with a moved base.** Branch protection is strict, so a PR merges only when it is up to date with its base;
   when another PR lands first, the open one has to catch up.
   - **No conflict:** push everything first (`pr-state.sh` shows `sync: in-sync`), then let GitHub do it:
     `gh api graphql -f query='mutation($id:ID!,$sha:GitObjectID!){updatePullRequestBranch(input:{pullRequestId:$id,
     updateMethod:REBASE,expectedHeadOid:$sha}){pullRequest{number}}}' -f id=<PR node id> -f sha=<local head>`, with the
     node id from `gh pr view <n> --json id -q .id` (the REST `update-branch` endpoint has no rebase option and would add a
     merge commit). GitHub rebases on its side and refuses if its head is not yours; no local force-push. Then
     `git fetch && git reset --keep origin/<branch>` in the worktree. The reset moves the branch to GitHub's rewritten
     head, so a commit made locally in between would drop off: commit nothing between the two.
   - **A conflict, on a PR squash-merged into `main`** (chore or planning-only): `git merge origin/main`, resolve, commit,
     push normally. The squash flattens the merge commit.
   - **A conflict, on a PR rebase-merged into a spec branch** (phase or chore): GitHub refuses a rebase merge of a PR that
     holds merge commits, so rebase and force-push. The user authorised this for your own phase and chore branches
     (2026-11-23); it needs no question:
     1. `git fetch origin` and note the branch's remote head: `old=$(git rev-parse origin/<branch>)`.
     2. `git rebase origin/spec/<change>`; resolve each conflict, `git add` the files, `git rebase --continue`.
     3. Re-run what the conflict touched (`make check`, or the targets for those files) before pushing.
     4. `git push --force-with-lease=<branch>:$old origin <branch>`. The lease refuses the push if anyone else pushed to the
        branch in the meantime: fetch, look, and redo from 1, never `--force`.
     5. Watch CI on the new head (`pr-watch.sh`, which waits for GitHub to show it).
     6. The `after_rebase.py` hook then lists the process files the new base brought; apply any new rule to the phase's
        existing work (`phase-lifecycle`, "During the phase"). After a GitHub-side update-branch (which rewrites the
        branch) it reports once the local branch matches it (`git fetch && git reset --keep origin/<branch>`, as in the
        no-conflict step above).

     Never force-push `main` or a `spec/*` branch (the pre-push hook and branch protection refuse it anyway), or a branch
     another session works on. If the auto-mode classifier still blocks step 4, report it with the exact command for the
     user to run with `!`.
5. Every report to the user states the branch, whether it is pushed (`sync: in-sync`) and the PR number, state and draft flag,
   from `deploy/gh/pr-state.sh`.

## CI at hand-off points

Check CI at hand-offs, not after every push: handing UAT or a review to the user, all tasks of a phase or group done, before a
Copilot request, before saying "green" or "ready". Then fix what fails before the next hand-off.

- **CI runs in tiers** (user, 2026-11-26; `docs/architecture/physical.md`, "CI and quality gates"). A draft PR runs no job:
  every check reads skipped, `pr-state.sh` prints `ci: skipped`, and `pr-watch.sh` exits 8. For a hand-off while the PR is a
  draft, run `deploy/gh/pr-ci.sh <n>` (light jobs; `--full` adds the heavy ones, about 35 runner-minutes) and watch that head.
  The dispatched runs attach to the commit and may not show in the PR's checks list, so a report about CI on a draft gives
  the run links `pr-ci.sh` prints and says those runs are not in the PR's checks list (round 10 F5).
  A ready PR into a spec branch runs the light jobs only; its heavy checks read skipped, which is green. PRs into `main` run all.
  Changing a PR's base to `main` starts no run, so it keeps its skipped heavy checks: push a commit, or close and reopen it.
- Run `deploy/gh/pr-watch.sh <n>` as a background command (a foreground `sleep` is blocked). The harness reports when it exits.
  Started right after a push, it waits until GitHub shows the pushed head (`--head <sha>` names one) before reading checks, so it
  cannot report on the previous head; exit 7 means the head never arrived within 120 s.
- Exit 0: every required check is present on the head and all checks passed. 1: a check failed (the table and the end of each
  failed log are printed). 3: timeout. 4: no checks appeared on the head within 120 s. 5 (`--copilot`): no Copilot review of the
  head and no request pending, so request one first with `pr-copilot.sh`. 6: required checks still missing 600 s
  (`WATCH_REQUIRED_GRACE`) after the head changed, with nothing pending; the names are listed. A push while it waits moves it to
  the new head and restarts both graces. A queued re-run of a check counts as pending, not as the earlier finished run.
- "All checks passed" means all **required** checks: GitHub registers each workflow's checks at its own time, so "none pending" can
  describe a partial set. The required names come from the base branch's protection (API), else `deploy/github/protect-main.sh`;
  if neither is readable the scripts warn that the set may be partial. Exit 6 means a workflow did not start or a job was renamed.
  The progress line shows `required: N/M present`.
- Diagnose from the log, reproduce locally (`make check`, or the failing target), fix, push, watch again.
- The check is on CI results, never inferred from the reviews. A watcher that looks only at reviews misses a red build.
- **Earlier heads too.** `pr-state.sh` prints `earlier_failures:`, the failed runs on earlier heads of the branch since its last
  all-green head. A push that goes green hides the red run before it. Read each one listed and fix it or explain it before the
  hand-off (next section). The same walkthrough flake failed once in each of two phases and nobody read either run (round 4 F1).

## Flaky tests

A test that fails and then passes unchanged is a bug in the test, usually a timing wait: poll for the condition with a timeout
instead of a fixed sleep or one read. Do not re-run until green and call it done. Re-run only to diagnose, then fix the test and
say so in the commit message (`fix(test): <name> was flaky because ...`).

## Copilot review rounds

**When Copilot is paused** (AGENTS.md "Branches, pull requests and reviews"): `pr-state.sh` reads `copilot_quota: exhausted`
(the account's premium-request quota is used up until the date shown; from `gh api copilot_internal/user`, an undocumented
endpoint), or the user has paused it. `pr-copilot.sh` refuses while the quota is used up or unreadable. Request no review and
skip the gate's Copilot steps. A PR is marked ready and merged on CI green, `make pre-pr` (or `make check` for a
chore) and the `code-review` skill. Write `Copilot: skipped (paused)` in the PR body and the gate record. Ask before resuming;
only the user lifts the pause.

Request a review when the code of this round is done and pushed, CI on the head is green, and no record is known to be stale
(`tasks.md`, the gate record, the PR body, the docs line). Never with pending local changes or while still editing.
`pr-copilot.sh` enforces the pushed and green parts and confirms the request through the issue timeline. A review takes 5 to
10 minutes: wait with `deploy/gh/pr-watch.sh <n> --copilot` in the background. Only a review of the current head ends the wait.

**The first round starts by itself.** Copilot reviews a PR automatically when it leaves draft (the user's Copilot setting,
2026-11-26), so `gh pr ready <n>` is a Copilot request too and takes the same conditions: CI green on the head, the own
reviews done, and Copilot not paused. A draft runs no CI, so first dispatch it with `deploy/gh/pr-ci.sh <n>` and wait for green, then
run `deploy/gh/pr-copilot.sh <n> --dry-run` (it checks those and the quota, and refuses a draft whose checks were all skipped);
when it refuses nothing, mark it ready, then wait with `deploy/gh/pr-watch.sh <n> --copilot` in the background and don't
also run `pr-copilot.sh`. While Copilot is paused (or the quota reads unknown), ask the user before marking a PR ready. A later
round, after fixes are pushed, is requested with `pr-copilot.sh`. "Ready" therefore means "under review", not "mergeable":
the PR merges when a round has no material findings (`phase-lifecycle`, Gate steps 10 and 11).

**A fix for a Copilot finding needs no local `code-review` round** (round 9 F2, Q2 (b), user, 2026-12-17). `pr-copilot.sh`
counts the files changed since the last Copilot-reviewed commit as covered when that review left threads, every review thread
is resolved and the history since that commit is linear (not after a rebase or a merge of the base). The next Copilot round reviews them. Push
nothing else in that window: other work after a Copilot round needs a record (`--since <that commit>`). Each material fix has a regression test and CI is green. The fix must address the issue but need
not follow Copilot's suggestion exactly, and may cover more than the finding when the fix surfaces something else. The rest
of this section is about the review before the first round and the gate's own rounds.

`pr-state.sh` prints `review_rounds: <used> of 3 in this window`, read from `review-record.py` (never written). A round that
follows a passing round (its checked record says `Verdict: pass`) starts a new window of three; the cap stops three rounds in
a row that find important issues (round 10 F1, Q1 (a)). When the window is used up, the report that asks the user to "mark
ready" or "merge" says that any further local round needs their OK past the cap, and asks for it in the same message (round 9
F2).

**A review record before every round** (round 6 F3, F5, Q1). Each review we run leaves a record (AGENTS.md, "Before opening a
pull request", step 2). Create it with `python3 -I deploy/review-record.py new code-review <target>` from the template
`.claude/skills/github-pr/templates/review-record.md`; the agent that ran the review fills Files reviewed, Findings and
Verdict, `python3 -I deploy/review-record.py check <file>` must pass, and the record is committed (it may be the only commit
after the reviewed head). `pr-copilot.sh` refuses a round unless a checked `code-review` record covers the head. For a second
or later round the review targets the files changed since the last Copilot review, passed to `code-review` as paths (`new
code-review --since <commit> <paths>`), not the whole PR (user, Q1: "(a) but targeted to edited files only"). The first
round, started by `gh pr ready`, takes the same record, made before marking the PR ready.

**A review covers the PR's diff, nothing wider** (round 8 F1, Q1 (a), user, 2026-12-12). The gate and first-round review's
target is the PR number: the files the PR changes, not the whole codebase and not planning files the PR does not touch. A
review that wanders outside the diff starts rounds that find nothing about the PR. Before saying anything about another
review round, run `pr-copilot.sh <n> --dry-run` and read which files it reports as uncovered by a record.

The brief of every `code-review` starts with its targets (PR number, branch or paths) and then says, besides the severity rule
of AGENTS.md step 2: the error handling, exit codes and output layout of developer and evaluation tools are implementation
choices, not design to send to the user (AGENTS.md, "Tooling internals", round 7 F7). The
`review_target` hook reads only the leading targets, so the prose may name commits.

`covers` matches a record to a file by the file's own change against the base, so a rebase onto a moved base keeps the records
valid, and an edit after the review does not (round 7 F1). The change's planning records need no record: `tasks.md`,
`HANDOFF.md`, `phase-*-uat-plan.md`, `questions/` and `start-prompts/` in the change folder, and the top-level `questions/` and `questions/retros/`
(round 7 F2). `design.md` and the specs still do.

The round loop:

1. **Threads.** `deploy/gh/pr-threads.sh <n>`. Read the threads and the "previously missed issues" section of the review body.
   That section has no threads, so track those findings yourself.
2. **Triage** each finding (next section). Compare each material finding's component with the local rounds' findings: a
   repeat cluster goes to the user as AGENTS.md's cluster rule says (round 9 F3).
3. **Fix** the material ones with a regression test, for the whole class (Materiality). Commit, push, wait for CI. A fix for
   a Copilot finding needs no local review round (above); the next Copilot round reviews it.
4. **Reply and resolve.** `pr-reply.sh` with a body file: the commit and test, or the reason nothing changed. Resolve the thread.
5. **Summary comment** on the PR (`gh pr comment <n> --body-file <file>`): each finding, fixed or declined, and why.
6. Ask for another round only if the fixes were material. Stop when a round has no new material findings.

## Materiality

Material means a real defect, a data or privacy risk, a broken test or gate, or a record that contradicts another. A finding that
says a check, gate or guard can pass when it should fail is material, never a nit (round 10 F2). Fix it with a
regression test. When the finding shows a check being bypassed (another spelling, port, case, a rename, a nested copy, a
symlink), the test covers the class: list the equivalent inputs, not only the one the reviewer named. Twice in M4 a fix closed
the example and the next round found its variant. A malformed-input finding in a reader is fixed for every field the reader
takes, with the tests of the `test-planning` lens "file and record readers", not only for the example (round 5 F1).

**Fix the class, not the example.** Before committing a fix, list the other places in the PR with the same weakness: every
reader of the same files, every call site of the same helper, and weaknesses that are not a type (stale or foreign input, an
edit that hides entries). Fix and test them in the same commit (round 6 F3: four classes came back in a second Copilot round).

Style, speculative and out-of-scope items get a reply with the reason, then resolve. If a finding looks confusing
or at odds with the intended design or scope, put it to the user (a question round or chat) instead of fixing it silently: it may
point to a broader design issue.

## Merging

Only when the user says so.

- Phase or chore PR into a spec branch: `gh pr merge <n> --rebase` (linear history; every commit kept).
- Spec branch into `main`: `gh pr merge <n> --squash --subject "<type>: <change summary> (#<n>)" --body-file <file>`, one commit
  per change (user, 2026-11-22). A rebase merge is no option there: GitHub refuses it for a PR of more than 100 commits
  (`rebaseable: false` with `mergeable_state: clean`) and for one that holds merge commits.
- Chore or planning-only PR into `main`: `gh pr merge <n> --squash`.
- Never lift or loosen `main`'s protection to get a merge through, and never offer it as an option. A spec branch's protection
  may be lifted for a documented step and is restored right after (`phase-lifecycle`).
After the merge, the close-out in the `phase-lifecycle` skill applies (branch cleanup, memory, handoff).

## Reporting

Verify before you claim. Before saying a Copilot request did not register, read `copilot_request` in `deploy/gh/pr-state.sh` (the
timeline; the PR's `requested_reviewers` reads empty even on success). Before saying "green", read `checks:`, `required:` (it must be
N/N, with no `missing_required:` line) for the head, and `local_is_pr_head`. If a report was wrong, correct it in the next message.

While a fix-and-review loop is past its second round, every report carries one line on its trend: the round, the important
findings per round (for example 7→5→5), where they cluster, and the time spent so far. Before a fourth round the cap in AGENTS.md
("Before opening a pull request", step 2) applies.

End every report with **Waiting on you:**: each file the user is to answer (a Markdown link with the absolute path, never in
backticks), each go-ahead or decision, or "nothing". List the implementation choices you made under **Decided for you** (AGENTS.md, "Questions and decisions").

## A refused step

When the auto-mode classifier or a shell safety check refuses a documented step, don't hand it to the user and don't drop it.
The usual cause is a long inline chain, or a heredoc whose text looks destructive (`run --rm`). Retry it as the repo's script
for that step (`deploy/github/sync-spec-branch.sh` for a spec branch's protection, round 4 F6), or as a named script file in the
scratchpad, and say what you did. Ask the user only if the script is refused too.

## Delegation

A single `pr-watch.sh` run needs no agent: run it in the background, and its output is already a short table. Hand a
procedure to the `script-runner` agent (Haiku): steps with a clear goal and fixed tooling that end in a summary and any
deviation from what was expected. For example: "wait for CI on the head; if a check fails, fetch its log and give the failing
tests and their first error lines", or "list the unresolved threads of PRs 9, 12 and 13, one line each". Triage and fixes stay in
the main session. Run `pr-copilot.sh` and `pr-reply.sh` yourself: they write to GitHub.
