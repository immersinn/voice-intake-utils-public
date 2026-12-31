---
name: phase-work-retro
description: Run a process retrospective on how the work went (not the product) since the last retro, from the session transcripts, PR review threads, fix commits, CI failures and question rounds, and turn the lessons into proposed changes to AGENTS.md, skills and tools that are specific to this repo but independent of any phase's tasks. Use at the close-out of each phase of a multi-phase change (phase retro) and at a change's close-out (change retro), when the user asks for a retro, lessons learned or a process review, or when the user has answered a retro round and its answers need applying.
allowed-tools: Bash(python3 -I .claude/skills/phase-work-retro/scripts/transcript-digest.py:*), Bash(deploy/gh/pr-threads.sh:*)
---

A retro looks at **how the work went**: what the user had to correct, ask twice or redirect, what our own reviews missed and an
outside review found, what broke in CI, which tools were missing or misused, and whether the last retro's changes held. Its
output is a findings round for the user, then, once they answer, changes to checked-in instructions and tools. Nothing goes only
into agent memory or chat: another clone or a sub-agent never sees those.

Lessons must be **repo-specific but task-agnostic**. Test each finding by asking whether it would have helped a phase with
entirely different tasks. Name the mechanism, not the feature: "a guard recognised the live stack by how its URL was spelled",
not "the walkthrough config compared strings". A finding that is really a product bug becomes a task or a backlog entry, not a
process change.

## Two kinds of retro

When each runs is in `openspec/WORKFLOW.md`, "Process retros" (user, 2026-11-23).

- **Phase retro**: the detailed review below, over one phase. A single-phase change gets this one at its close-out.
- **Change retro**, at a multi-phase change's close-out: a lighter pass. Look at the overall flow and the cross-phase issues (a
  handoff that lost something, a problem that came back in a later phase, work redone across phases). Review the process changes
  adopted during the change: the follow-through of each phase retro, and the skill-use table (step 2.10). Do not repeat the
  phase reviews. The last phase's detailed review goes in the same round, as its own part.

## 1. Scope

1. **The window.** It starts where the last retro ended: the newest `questions/retros/round-*-retro*.md` and the `process-retro-*`
   memory note give its date. It ends now.
2. **Sessions.** `python3 -I .claude/skills/phase-work-retro/scripts/transcript-digest.py sessions --since <date>` lists every
   session in this repository's transcript folder, with title, time span, branches and counts of prompts, interruptions,
   rejections, denials and compactions. Include every session that worked in the repo during the window (phase work, planning,
   chores), not only the one that asked for the retro. A session started from another worktree keeps its transcripts under that
   worktree's folder; pass `--dir` for it.
3. **PRs.** `gh pr list --state all --search "created:>=<date>" --json number,title,state,mergedAt`.

## 2. Evidence (read-only)

Gather before judging. Hand long runs to the `script-runner` agent (Haiku) with the exact commands and the question; keep the
reading of the results and the judgement in this session.

1. **The user's words.** `transcript-digest.py prompts --since <date> --context` prints what the user typed, with the agent
   message each prompt answered and markers for interruptions, rejected tool calls and denied permissions. Look for
   corrections, the same request made twice, "which file do I need to…", redirections ("just do X"), apologies or
   impatience, and answers that are questions back.
2. **The agent's own error log.** `transcript-digest.py fixes --since <date>` prints the "Errors and fixes" section of every
   compaction summary.
3. **Denials and rejections.** For each `!!` marker, find what was blocked and why: the auto-mode classifier or the user. Two
   denials of the same kind of step mean a procedure or a script is missing.
4. **Sub-agents.** `transcript-digest.py agents --since <date>`: the model mix and what each agent was for. Check briefs against
   `.claude/skills/openspec-apply-change/brief.md` where it matters.
5. **Review findings.** For each PR, `deploy/gh/pr-threads.sh <n> --all`. Classify every finding by mechanism (guard bypass,
   race, error path, test that skips or waits on a timer, records that disagree, unpinned tool, accessibility, privacy), by
   where the code lives (product, tests, tooling, docs), and by whether our own `code-review`, `security-review` or `ci-review`
   ran on it. Mark the deeper variants: the same weakness found again after a fix closed only the example.
6. **CI and fix commits.** `gh pr view <n> --json commits` for commits named fix, flake or revert, and
   `gh run list --branch <branch> --status failure` for red runs: a flaky test or a real failure, and who noticed it first.
7. **Question rounds and UAT files** answered in the window: how many questions, how many answered with the default and nothing
   more, how many with "you pick", and which answers corrected a wrong premise.
8. **Agent memory.** Rules saved in the window that every session needs belong in the repo. List them.
9. **Follow-through.** For each change the last retro adopted: did this window use it (counts from the steps above), and did
   the problem it targeted come back?
10. **Skill use.** `transcript-digest.py skills --since <date>` counts, per project skill, the times it was invoked and the tool
    calls that named its `SKILL.md`. Update the table in `openspec/WORKFLOW.md` ("Skill use") with the new window. A skill unused
    over two windows is a finding: it is not triggered where it should be, or it is not needed.

Privacy: the digest prints only typed prompts, the agent's own messages and summaries, never tool output. Do not open pipeline
data or quote recording or transcript text. Quote the user's words only where a finding rests on them.

## 3. Synthesis

- Group the evidence by mechanism. One occurrence is not a pattern unless it was costly; two are.
- Each finding gives what happened (counts and one or two instances), what it cost (rework, extra PRs or CI runs, prompts the
  user had to send), why the current instructions or tools did not prevent it (missing, in the wrong place, written but not
  followed), and the proposed change: the file, and one line on what changes.
- Prefer, in this order: a script or test fix, which cannot be forgotten; a line in the skill at the step where it applies; an
  AGENTS.md rule. Broad checklists and repo-wide scans were turned down in the M3 retro; propose targeted fixes.
- A rule that exists but was not followed is a finding about the rule: the step never triggers it, or it is wrong. Say which.
- Drop one-offs without cost, outages and slips already fixed in code with a test. List them in one line under "Already
  handled".
- At most about ten findings. Also say in a few lines what worked, so it is not undone.

## 4. The round

Write it with the `decision-round` skill's conventions, in `questions/retros/round-<N>-<topic>-process-retro.md` (a retro
spans changes; N is one more than the highest round in that folder). Layout:

1. A header that says nothing is applied until the user answers. A retro changes how every session works, so its defaults are
   not applied ahead of the answers, unlike a plan round.
2. **Since the last retro:** the follow-through, one line per adopted change.
3. **Findings** `F1`, `F2`, … each with its evidence, a **Proposed:** line and a **Comment:** line. A blank comment applies the
   proposal as written.
4. **Questions** in the `decision-round` format, only where a finding has two real options and a wrong guess would cost rework or
   change how the user works. Usually zero to three.
5. **What worked** and **Already handled**, briefly.
6. **Anything else?**

Report the file's full path and one line per finding.

## 5. Applying the answers

1. Re-read the round from disk. A blank comment applies the proposal; a comment that disagrees or narrows wins; a question back
   gets an answer with a recommendation.
2. Work on `chore/process-<topic>-retro` in its own worktree (`phase-lifecycle`, Start), from the branch the next work starts
   from (`main` between changes, the spec branch inside one). Push and open a draft PR after the first commit (`github-pr`).
3. Put each change where it acts: the script or test, then the skill step, then AGENTS.md. Move each process rule found in
   memory into the repo and cut the memory note down to project state, or delete it.
4. Before the PR: `make check`, the `code-review` skill, and `ci-review` when the diff touches CI files (AGENTS.md, "Before
   opening a pull request").
5. Record the retro in a `process-retro-<topic>` memory note: the round's path, what was adopted and the PR, so the next retro
   can check the follow-through.
6. Report with the PR link, what you decided where the answers left room (**Decided for you**), and what waits on the user.

## Guardrails

- Read-only until the round is answered: no edits to instructions, skills or tools, except this skill's own scripts.
- Do not touch another session's worktree or branch, and do not message another session without the user's go-ahead.
- Findings about the user's answers or pace are not findings. The user's time is theirs; the retro is about what the agent and
  its tools can change.
