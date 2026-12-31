---
name: openspec-apply-change
description: Implement tasks from an OpenSpec change. Use when the user wants to start implementing, continue implementation, or work through tasks.
allowed-tools: Bash(openspec:*)
license: MIT
compatibility: Requires openspec CLI.
metadata:
  author: openspec
  version: "1.0"
  generatedBy: "1.6.0"
---

Implement tasks from an OpenSpec change.

**Store selection:** If the user names a store (a store is a standalone OpenSpec repo registered on this machine) or the work lives in one, run `openspec store list --json` to discover registered store ids, then pass `--store <id>` on the commands that read or write specs and changes (`new change`, `status`, `instructions`, `list`, `show`, `validate`, `archive`, `doctor`, `context`). Other commands do not take the flag. Hints printed by commands already carry the flag; keep it on follow-ups. Without a store, commands act on the nearest local `openspec/` root.

**Input**: Optionally specify a change name. If omitted, check if it can be inferred from conversation context. If vague or ambiguous you MUST prompt for available changes.

**Steps**

1. **Select the change**

   If a name is provided, use it. Otherwise:
   - Infer from conversation context if the user mentioned a change
   - Auto-select if only one active change exists
   - If ambiguous, run `openspec list --json` to get available changes and use the **AskUserQuestion tool** to let the user select

   Always announce: "Using change: <name>" and how to override (e.g., `/opsx:apply <other>`).

2. **Check status to understand the schema**
   ```bash
   openspec status --change "<name>" --json
   ```
   Parse the JSON to understand:
   - `schemaName`: The workflow being used (e.g., "spec-driven")
   - `planningHome`, `changeRoot`, and `actionContext`: planning scope and edit constraints
   - Which artifact contains the tasks (typically "tasks" for spec-driven, check status for others)

3. **Get apply instructions**

   ```bash
   openspec instructions apply --change "<name>" --json
   ```

   This returns:
   - `contextFiles`: artifact ID -> array of concrete file paths (varies by schema - could be proposal/specs/design/tasks or spec/tests/implementation/docs)
   - Progress (total, complete, remaining)
   - Task list with status
   - Dynamic instruction based on current state

   **Handle states:**
   - If `state: "blocked"` (missing artifacts): show message, suggest using openspec-continue-change
   - If `state: "all_done"`: congratulate, suggest archive
   - Otherwise: proceed to implementation

4. **Read context files**

   Read every file path listed under `contextFiles` from the apply instructions output.
   The files depend on the schema being used:
   - **spec-driven**: proposal, specs, design, tasks
   - Other schemas: follow the contextFiles from CLI output

5. **Show current progress**

   Display:
   - Schema being used
   - Progress: "N/M tasks complete"
   - Remaining tasks overview
   - Dynamic instruction from CLI

6. **Implement tasks (loop until done or blocked)**

   **First, give this session its own worktree.** Sessions often run in parallel on one clone (a phase session and a
   fix-up session, or two phases), and a shared working tree lets one session's `git checkout` switch the branch under the
   other and mix both sets of edits into one index. Before the first edit:

   ```bash
   git fetch
   git worktree add ../<repo>-<branch-slug> -b phase/<change>/<N> origin/spec/<change>   # new branch
   git worktree add ../<repo>-<branch-slug> phase/<change>/<N>                           # existing branch
   cd ../<repo>-<branch-slug> && uv sync --locked && (cd ui && npm ci)
   ```

   Work, run `make check`, commit and push from that directory; the hooks installed by `make hooks` apply to every worktree.
   Remove it with `git worktree remove ../<repo>-<branch-slug>` after the PR merges. If another session's uncommitted files
   show up in `git status`, stop: you are in a shared tree.

   For each pending task:
   - Show which task is being worked on
   - If the task adds a reader of on-disk data, run the `test-planning` lens "file and record readers" (lens 11) first
     and write its tests with the reader (round 5 F1)
   - Make the code changes required
   - Keep changes minimal and focused
   - Mark task complete in the tasks file: `- [ ]` → `- [x]`
   - Continue to next task

   **Pause if:**
   - Task is unclear → ask for clarification
   - Implementation reveals a design issue → suggest updating artifacts
   - Error or blocker encountered → report and wait for guidance
   - User interrupts

7. **Fan the work out across right-sized sub-agents (project rule)**

   The user expects implementation to be parallelised and delegated by default, not typed as a request each time.

   - **Run `test-planning` first.** Invoke it (the Skill tool; reading its file is not running it) at the start of applying a
     phase, and again before briefing agents for any task section that adds behaviour, since earlier phases may have changed
     what needs testing. Its scenarios go into the briefs (round 9 F3, user, 2026-12-17).

   - **Partition by write path.** Group the pending tasks into units that touch disjoint files (for example Python package, UI,
     CI and tooling, docs). Give each sub-agent an explicit "write only these paths" list and tell it which other agents are
     working concurrently. Never let two agents write the same file.
   - **Start every brief with the preamble** in `brief.md` next to this skill (write paths, project rules, live-system
     limits, design choices to report, the report format), filled in for the agent.
   - **Right-size the model.** Sonnet for implementing a well-specified task group (code, config, tests, Dockerfiles, docs
     transcription). Haiku for mechanical work and checks (a script plus a README section, a structural review, a lint pass,
     counting or verifying names), and the `script-runner` agent (`.claude/agents/script-runner.md`, Haiku) for script runs
     whose output only needs a summary. Keep the orchestrating session for integration, cross-cutting fixes, running
     `make check`, marking tasks, and committing.
   - **Agents that fill or edit a structured file** (a grading or review form) use the `form-filler` agent type
     (`.claude/agents/form-filler.md`: Read, Edit, Grep, Glob only). Agents run in the background here, so the Agent call
     returns at launch; several in one message still run in parallel. Its brief carries `Form file: <path>`,
     `Form pristine: <path>`, `Form field: <regex>` (repeatable) and `Text-free: <glob>` for files whose text must not appear
     in its report. At launch a hook validates the brief and says `form check armed for <file>` with the check command, or
     `form brief INVALID` (fix and relaunch). The stop hook makes the agent fix its own file (up to three tries); on
     completion you run the command from the launch message, `python3 -I .claude/hooks/form_check.py check FILE PRISTINE
     --field RE...`, before accepting its work, and reject and re-run from the pristine copy on a failure. (A foreground
     result gets `form check ok` or `form check FAILED` instead.) Any brief whose report
     must be text-free gets a `Text-free:` line, with or without Form lines: the stop hook runs on every agent type and
     blocks a report that quotes the protected files (up to three tries). The hooks are new: the first session that uses them confirms they fire and
     records it in its gate record (round 6 F4).
   - **Brief like a peer.** State the task ids, the contract with the other agents (paths, commands, names from design D18/D19),
     the verification the agent must run itself, and "do not commit, do not mark tasks". Point at the files to read rather
     than pasting them.
   - **Integrate, then verify once.** When the agents return, read their reports, resolve conflicts, run the full local gate
     (`make check`, hooks, image builds where relevant), run the `architecture-docs-sync` materiality check, mark tasks, and commit
     with conventional messages on the phase branch `phase/<change>/<N>` (cut from `spec/<change>`), using
     `deploy/commit-paths.sh MSGFILE PATH...` so other agents' edits are never stashed. Push and open the draft PR after the first
     commit and check CI at hand-off points (`github-pr`); the gate, handoff and close-out follow `phase-lifecycle`. `main`
     only receives the spec branch when the whole change is done.
   - **Surface design choices.** Agents report open design choices under "Questions": put them to the user before building
     on them. Their implementation choices come under "Decided": check them, and pass them on in your report under
     **Decided for you** (AGENTS.md, "Questions and decisions").
   - **Fold findings back into the plan.** Agents often surface design inconsistencies while implementing. Fix the artifacts with
     `openspec-update-change` in the same session rather than leaving notes.
   - Spawn fewer agents when the remaining work is small or tightly coupled; a handful of tool calls is cheaper done inline.
   - The same rules apply outside `/opsx:apply`: any request with two or more independent units (docs, skills, reviews,
     fixes) is fanned out the same way without the user asking (AGENTS.md, "Implementing with sub-agents").

8. **On completion or pause, show status**

   Display:
   - Tasks completed this session
   - Overall progress: "N/M tasks complete"
   - If all done: suggest archive
   - If paused: explain why and wait for guidance

**Output During Implementation**

```
## Implementing: <change-name> (schema: <schema-name>)

Working on task 3/7: <task description>
[...implementation happening...]
✓ Task complete

Working on task 4/7: <task description>
[...implementation happening...]
✓ Task complete
```

**Output On Completion**

```
## Implementation Complete

**Change:** <change-name>
**Schema:** <schema-name>
**Progress:** 7/7 tasks complete ✓

### Completed This Session
- [x] Task 1
- [x] Task 2
...

All tasks complete! Ready to archive this change.
```

**Output On Pause (Issue Encountered)**

```
## Implementation Paused

**Change:** <change-name>
**Schema:** <schema-name>
**Progress:** 4/7 tasks complete

### Issue Encountered
<description of the issue>

**Options:**
1. <option 1>
2. <option 2>
3. Other approach

What would you like to do?
```

**Guardrails**
- Keep going through tasks until done or blocked
- Always read context files before starting (from the apply instructions output)
- If task is ambiguous, pause and ask before implementing
- If implementation reveals issues, pause and suggest artifact updates
- Keep code changes minimal and scoped to each task
- Update task checkbox immediately after completing each task
- Pause on errors, blockers, or unclear requirements - don't guess
- Use contextFiles from CLI output, don't assume specific file names

**Fluid Workflow Integration**

This skill supports the "actions on a change" model:

- **Can be invoked anytime**: Before all artifacts are done (if tasks exist), after partial implementation, interleaved with other actions
- **Allows artifact updates**: If implementation reveals design issues, suggest updating artifacts - not phase-locked, work fluidly
