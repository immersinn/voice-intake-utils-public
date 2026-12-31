# VoiceIntake — Planning and process

The workflow rules for planning changes and improving how the work is done. Claude Code loads this file (through
`openspec/CLAUDE.md`) when a session reads or edits anything under `openspec/`. The root `AGENTS.md` holds the rules every
session needs (design decisions, branches, pushes, reports, commits, tools); this file adds the planning side. It is not named
`openspec/AGENTS.md` because OpenSpec's `init` and `update` delete that path as a legacy file (OpenSpec 1.6).

Review records (`openspec/reviews/`, `openspec/changes/<change>/reviews/`) are written and checked only through
`deploy/review-record.py`, which also keeps the per-branch review-round counter in `$(git rev-parse --git-common-dir)/voiceintake/review-rounds.json` (`new code-review` counts the round; a round that follows a passing round starts a new window of three, round 10 F1;
in a worktree `.git` is a file and the counter is in the main checkout's `.git`).
Never delete, edit or reset a file matching `$(git rev-parse --git-common-dir)/voiceintake/review-rounds*` unless the user asks and confirms when you ask
back (root `AGENTS.md`, "How agents should treat project tasks" and "Before opening a pull request" step 2).

## Planning with OpenSpec

All planning goes through [OpenSpec](https://github.com/Fission-AI/OpenSpec) (`openspec/`, schema `spec-driven`).

- A change has `proposal.md` (why), `specs/<capability>/spec.md` (requirements with `#### Scenario:` blocks), `design.md`
  (how, including diagrams) and `tasks.md` (checkbox tasks).
- Use the OpenSpec skills or commands: `/opsx:propose`, `/opsx:explore`, `/opsx:update`, `/opsx:apply`, `/opsx:sync`,
  `/opsx:archive`.
- When a plan adds or changes behaviour, or builds tooling that decides something (a guard, a gate, a consistency check, a
  preflight), the `test-planning` skill turns each requirement into positive and negative scenarios and test tasks before
  tasks are written (`openspec/config.yaml` rules ask for it).
- Run `openspec validate <change> --strict` after editing any artifact.
- Ideas that are not yet a change go in `openspec/backlog.md` with the date and where they came from.

## Plans reach `main` or their spec branch

Where a plan's PR goes depends on one question: **has work on the change started?** (user, 2026-12-13, refining the 2026-11-23
round 3 Q1 rule.)

- **Not started:** the change is a stub or a proposal that nobody is working on yet, written between changes or alongside
  another change's work (example: the stubs left by the initial scope's archive). Its planning files go to `main`: branch
  `chore/<change>/plan` from `main`, planning-only PR into `main`, squash merge.
- **Started:** the user has asked to work on the change, and finishing its plan counts as work on it ("fully plan out
  `<change>`" on a stub starts it). Before the first commit, cut `spec/<change>` from `main` (`phase-lifecycle` section 0,
  "Change start"). From then on every PR of the change, plan edits included, branches from the spec branch and goes into it:
  `chore/<change>/plan`, the phases, other chores. `main` gets the plan with the code, in the change's one squash merge.
- **A stub or side item found during a change's work** (a new stub, a backlog-sized idea that needs a file) goes on the branch
  being worked on and reaches `main` with the change. Planning-only PRs into `main` stay for work between changes. No extra
  branches or PRs for side items (round 9 F1, Q1; user, 2026-12-14: "everything goes where we are currently working. Don't
  overcomplicate things").
- **Unsure?** If this session's work is on the change itself (its plan, its question rounds, its code), it has started. If the
  change merely gets noted for later, it has not.

A spec branch cut at the start of planning may have to catch up with `main` before its first phase; `phase-lifecycle` section
0 has the one-off sync.

- **Planning-only PR.** It changes only Markdown files and `.openspec.yaml` under `openspec/changes/<change>/` (not the
  archive), `openspec/backlog.md`, or Markdown files at the top level of `questions/` or in `questions/retros/`. It goes into
  `main` or into the change's spec branch, as above.
- **Lighter checks.** `openspec validate <change> --strict`, the `spec-review` skill and
  `.claude/skills/spec-review/check_md.py` on the changed files replace `make check`, `code-review`, `ci-review`,
  `security-review` and the docs check. In CI the `changes` job recognises a planning-only PR (`deploy/planning-only.py`,
  the same definition) and the build and test jobs skip; `workflows-lint`, `secrets` and the other security jobs still run.
  It merges when the user says so: by squash into `main`, by rebase into a spec branch.

## Question rounds

Open questions for the user go in `openspec/changes/<change>/questions/round-N-<topic>.md`, next to the change they refine,
so they are archived with it. Use the top-level `questions/` folder only when no change is clearly being worked on yet (for
example early exploration) or the questions span changes (other than process retros, which go in `questions/retros/`). Move those files into the change's folder once a
change exists. Each question has options, a **Default:** and an **Answer:** line, and the user answers in the file. The
`decision-round` skill writes a round and folds the answers back. What goes to the user at all is in the root `AGENTS.md`,
"Questions and decisions".

## Reviewing plans

Use the `spec-review` skill to check OpenSpec artifacts for formatting problems (Markdown, Mermaid, tables), cross-artifact
inconsistencies and leftovers from superseded decisions.

## Process retros

The `phase-work-retro` skill reviews how the work went: what the user had to correct or ask twice, what our reviews missed,
CI failures, tool gaps and denials. It proposes changes to the instructions, skills and tools as a round in
`questions/retros/`. Nothing from a retro is applied before the user answers it, and its lessons go into the repo, not into agent
memory. When it runs (user, 2026-11-23, round 3 Q2):

- **Phase retro**, at the close-out of each phase of a multi-phase change except the last: the detailed review of that phase.
- **Change retro**, at the change's close-out (the archive step). For a single-phase change it is the same detailed review.
  For a multi-phase change it is a lighter pass: the overall flow and cross-phase issues, and a review of the process changes
  adopted during the change (did they hold, which skills were used), without repeating the earlier phase reviews. The last
  phase's detailed review goes in the same round as its own part.

## Skill use

Updated at each retro from `transcript-digest.py skills` (main sessions only; sub-agents are not counted). "Invoked" counts
the Skill tool and commands the user typed (`/spec-review`, `/opsx:apply`). "Read" counts tool calls that name the skill's
`SKILL.md`, edits included, so a skill being written shows reads too. A skill nobody used over two windows is a retro finding:
it is not triggered where it should be, or it is not needed.

Not every skill is a phase skill. `openspec-explore` is planning, started by the user (`/opsx:explore`), and
`openspec-sync-specs` is covered by the archive at a change's close-out. They count as unused only over windows where they would
apply (round 4 F10).

Window 2026-11-23 to 2026-11-26 (`compare-transcription-models` Phases 0 to 2; up to the round 4 retro). "Before" is the
previous window (2026-11-21 to 2026-11-23, M4 and the merge into `main`), as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 2 | 1 | 1 / 7 | |
| `ci-review` | 2 | 1 | 2 / 1 | |
| `decision-round` | 2 | 5 | 2 / 4 | |
| `docker-stack` | 1 | 7 | 0 / 26 | |
| `github-pr` | 0 | 16 | 0 / 14 | used by reading, never invoked |
| `openspec-apply-change` | 1 | 6 | 0 / 5 | |
| `openspec-archive-change` | 0 | 0 | 0 / 1 | archive time; no change archived in the window |
| `openspec-explore` | 0 | 0 | 0 / 0 | planning, started by the user |
| `openspec-propose` | 0 | 0 | 0 / 2 | planning |
| `openspec-sync-specs` | 0 | 0 | 0 / 0 | covered by the archive |
| `openspec-update-change` | 0 | 0 | 0 / 2 | plan edits in the phases were made inline; `spec-review` at Gate step 9 now checks them (round 4 F9) |
| `phase-lifecycle` | 2 | 15 | 0 / 25 | |
| `phase-work-retro` | 1 | 9 | 0 / 0 | |
| `project-setup` | 0 | 0 | 0 / 4 | for a new install; unused over two windows, but no new install happened |
| `spec-review` | 2 | 0 | 1 / 1 | both in Phase 1 |
| `test-planning` | 0 | 5 | 0 / 8 | all reads in Phase 1; Phase 2 added `--seed-from` and `--cooldown` without it |
| `code-review` (built-in) | 7 | – | 2 / – | |
| `security-review` (built-in) | 1 | – | 1 / – | read the wrong folder from a worktree (round 4 F5) |

Window 2026-11-26 16:40 to 2026-11-27 (`compare-transcription-models` Phase 3 and the round 4 and tiered-CI sessions; up to the
round 5 retro). "Before" is the previous window (2026-11-23 to 2026-11-26), as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 0 | 1 | 2 / 1 | run through a sub-agent |
| `ci-review` | 0 | 0 | 2 / 1 | not needed in the window |
| `decision-round` | 0 | 0 | 2 / 5 | not needed in the window |
| `docker-stack` | 0 | 4 | 1 / 7 | |
| `github-pr` | 0 | 16 | 0 / 16 | used by reading, never invoked |
| `openspec-apply-change` | 1 | 1 | 1 / 6 | |
| `openspec-update-change` | 0 | 0 | 0 / 0 | not needed in the window |
| `phase-lifecycle` | 1 | 16 | 2 / 15 | |
| `phase-work-retro` | 1 | 0 | 1 / 9 | this round |
| `spec-review` | 1 | 0 | 2 / 0 | |
| `test-planning` | 0 | 0 | 0 / 5 | not used though the phase added behaviour (round 5 F1) |
| `code-review` (built-in) | 4 | – | 7 / – | |
| `security-review` (built-in) | 1 | – | 1 / – | |

Window 2026-11-27 to 2026-11-29 (`compare-transcription-models` Phase 4, its fix-up and the round 5 session; up to the round 6
retro). "Before" is the previous window (2026-11-26 16:40 to 2026-11-27), as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 1 | 2 | 0 / 1 | |
| `ci-review` | 1 | 0 | 0 / 0 | PR 29 |
| `decision-round` | 0 | 2 | 0 / 0 | |
| `docker-stack` | 0 | 0 | 0 / 4 | the live stack was not touched |
| `github-pr` | 0 | 6 | 0 / 16 | used by reading |
| `openspec-apply-change` | 0 | 4 | 1 / 1 | used by reading |
| `openspec-update-change` | 0 | 0 | 0 / 0 | not needed in the window |
| `phase-lifecycle` | 2 | 6 | 1 / 16 | |
| `phase-work-retro` | 1 | 5 | 1 / 0 | round 5 applied, round 6 |
| `spec-review` | 0 | 0 | 1 / 0 | not run after design edits in Phase 4 (Gate step 9) |
| `test-planning` | 0 | 3 | 0 / 0 | read in the fix-up only (round 6 F3) |
| `code-review` (built-in) | 4 | – | 4 / – | one returned nothing (round 6 F5) |
| `security-review` (built-in) | 2 | – | 1 / – | through sub-agents |

`openspec-archive-change`, `-explore`, `-propose`, `-sync-specs` and `project-setup` were 0 / 0 in the window: not needed.

Window 2026-12-04 to 2026-12-08 (`compare-transcription-models` Phase 5, the end of the round 6 session with PRs 30, 32 and 34;
up to the round 7 retro). "Before" is the previous window (2026-11-27 to 2026-11-29), as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 1 | 3 | 1 / 2 | |
| `ci-review` | 0 | 1 | 1 / 0 | PR 34 |
| `decision-round` | 0 | 0 | 0 / 2 | questions were asked in chat |
| `docker-stack` | 0 | 0 | 0 / 0 | not read before the real run on live data (round 7 F8) |
| `github-pr` | 0 | 40 | 0 / 6 | used by reading |
| `openspec-apply-change` | 0 | 16 | 0 / 4 | used by reading |
| `phase-lifecycle` | 1 | 21 | 2 / 6 | |
| `phase-work-retro` | 2 | 0 | 1 / 5 | round 7 |
| `spec-review` | 1 | 0 | 0 / 0 | |
| `test-planning` | 1 | 2 | 0 / 3 | no telemetry scenario (round 7 F5) |
| `code-review` (built-in) | 51 | – | 4 / – | the PR 30 loop (33 rounds), PR 34 and 9 Phase 5 reviews |

`openspec-archive-change`, `-explore`, `-propose`, `-sync-specs`, `-update-change` and `project-setup` were 0 / 0: not needed.
`docker-stack` was not read over two windows; the scratch environment for real-data runs (round 7 F8, backlog) belongs there.

Window 2026-12-07 to 2026-12-12 (`compare-transcription-models` Phase 6, the close-out and the round 7 session; up to the
round 8 retro). "Before" is the window 2026-12-04 to 2026-12-08, as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 0 | 2 | 1 / 3 | |
| `ci-review` | 1 | 1 | 0 / 1 | PR 38 |
| `decision-round` | 0 | 6 | 0 / 0 | rounds written as files (round 8 F6) |
| `docker-stack` | 0 | 15 | 0 / 0 | real run on a scratch stack |
| `github-pr` | 0 | 15 | 0 / 40 | used by reading |
| `openspec-apply-change` | 0 | 0 | 0 / 16 | work fanned out by brief, not by the skill |
| `openspec-archive-change` | 1 | 0 | 0 / 0 | the change's archive (PR 39) |
| `phase-lifecycle` | 0 | 14 | 1 / 21 | |
| `phase-work-retro` | 1 | 2 | 2 / 0 | round 8 |
| `project-setup` | 0 | 1 | 0 / 0 | |
| `spec-review` | 1 | 0 | 1 / 0 | |
| `test-planning` | 0 | 8 | 1 / 2 | the report added behaviour; round 8 F2; now to be invoked (F6, Q3) |
| `code-review` (built-in) | 14 | – | 51 / – | six Phase 6 rounds, PR 38, PR 39 |

`openspec-explore`, `-propose`, `-sync-specs` and `-update-change` were 0 / 0: not needed (the planning of
`adopt-fluid-speech-pro` was in the model-switch session). `security-review` (built-in) is not in the digest's counts; Phase 6
ran one through a sub-agent (2026-12-07).

Window 2026-12-12 to 2026-12-15 (`adopt-fluid-speech-pro` planning and M1; up to the round 9 retro). "Before" is the window
2026-12-07 to 2026-12-12, as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 0 | 1 | 0 / 2 | materiality check run inline |
| `ci-review` | 1 | 0 | 1 / 1 | three records on PR 47 |
| `decision-round` | 0 | 1 | 0 / 6 | five rounds written by hand (round 9 F4) |
| `docker-stack` | 0 | 0 | 0 / 15 | M1 used throwaway stacks only |
| `github-pr` | 1 | 2 | 0 / 15 | |
| `openspec-apply-change` | 1 | 0 | 0 / 0 | M1 start |
| `openspec-archive-change` | 0 | 0 | 1 / 0 | nothing archived |
| `phase-lifecycle` | 1 | 25 | 0 / 14 | |
| `phase-work-retro` | 1 | 0 | 1 / 2 | round 9 |
| `project-setup` | 0 | 0 | 0 / 1 | no new install |
| `spec-review` | 2 | 0 | 1 / 0 | |
| `test-planning` | 0 | 2 | 0 / 8 | not invoked over two windows (round 9 F3) |
| `code-review` (built-in) | 9 | – | 14 / – | PR 45 rounds 1 to 3, PR 47 rounds 1 to 6 |

`openspec-explore`, `-propose`, `-sync-specs` and `-update-change` were 0 / 0: the plan and the folds of rounds 1 to 5 were
written inline. `security-review` ran once through a Sonnet sub-agent (PR 47).

Window 2026-12-15 06:26 to 2026-12-16 07:00 (`adopt-fluid-speech-pro` M2; up to the round 10 retro). "Before" is the window
2026-12-12 to 2026-12-15, as invoked / read:

| Skill | Invoked | Read | Before | Note |
| --- | --- | --- | --- | --- |
| `architecture-docs-sync` | 0 | 0 | 0 / 1 | docs flip done inline; unused over two windows (round 10 F6) |
| `ci-review` | 0 | 0 | 1 / 0 | no CI files changed |
| `decision-round` | 0 | 0 | 0 / 1 | no question round in M2 |
| `docker-stack` | 0 | 0 | 0 / 0 | the live switch followed the runbook, by design |
| `github-pr` | 0 | 2 | 1 / 2 | |
| `openspec-apply-change` | 0 | 0 | 1 / 0 | one task wave, briefed inline |
| `openspec-archive-change` | 0 | 0 | 0 / 0 | archive due at the close-out |
| `phase-lifecycle` | 1 | 3 | 1 / 25 | |
| `phase-work-retro` | 2 | 0 | 1 / 0 | round 9 tail and round 10 |
| `project-setup` | 0 | 0 | 0 / 0 | no new install |
| `spec-review` | 0 | 0 | 2 / 0 | design rows 44 to 49 added without it |
| `test-planning` | 0 | 2 | 0 / 2 | not invoked over three windows (round 9 F3, round 10 F2) |
| `code-review` (built-in) | 6 | – | 9 / – | PR 50 rounds 1 to 4, PR 51 rounds 5 and 6; rounds 7 and 8 inline |
