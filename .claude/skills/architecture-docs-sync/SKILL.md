---
name: architecture-docs-sync
description: Keep the project's living architecture docs in docs/ in step with the code. Use during the self-review at the end of any implementation work and before reporting a task, milestone or change complete; whenever work adds or alters a use case, service, container, volume, host unit, CI job, table, enum, error code, API endpoint, CLI command, UI route, config key, process or state flow, or a stack-level technology choice; and when the user asks to check or update the project docs.
---

OpenSpec changes are **deltas**. `docs/` is the **current state**. A reader of `docs/` must never have to replay archived changes to
learn how the system works today. This skill is the step that keeps the two in sync; it runs as part of finishing work, not as a
separate project.

## When it runs

- At the end of `/opsx:apply` work, before the completion summary (step 8 of that skill).
- Before marking any gate task done (tasks.md milestones end with one).
- When the user asks to update or check the docs.
- **Not** for planning artifacts alone: a change's `design.md` is the plan, `docs/` describes what is built. Docs change when
  the code does (or at the gate, for status lines).

## Layout of `docs/`

| File | Holds | Seeded from (initial change) |
| --- | --- | --- |
| `docs/README.md` | Index, reading order, "Last synced: <change>, <date>" | — |
| `docs/architecture/conceptual.md` | Actors, use cases, capabilities, system context diagram (C4 level 1), non-goals | proposal.md, design D16 |
| `docs/architecture/logical.md` | Services and components, data flow, state machines, sequence diagrams (C4 levels 2–3) | design D2, D5, D5a, D8, D9–D13 |
| `docs/architecture/physical.md` | Deployment: Compose services, images, volumes, bind mounts, ports, host units, CI | design D2, D3, D6, D19 |
| `docs/data-model.md` | Tables, columns, constraints, status enums, error codes | design D7, D18 |
| `docs/interfaces.md` | API endpoints, CLI commands and flags, UI routes, config keys and defaults, metrics and span names | design D14, D15, D18 |
| `docs/adr/NNNN-<slug>.md` | One architecture decision record per decision | design D1 and the resolved-decisions table |
| `docs/runbook.md` | Operating the system: install, host trigger, backups and restore, troubleshooting | README troubleshooting, design Risks |

Each architecture doc carries a status line: `Status: planned` until the milestone that implements it passes its gate, then
`Status: implemented (M<N>)`. Diagrams are Mermaid. Link to code paths (`src/voiceintake/transfer/`) and to `openspec/specs/` for
requirement detail instead of copying it.

## ADR format (MADR-lite)

```markdown
# ADR-0007: Category assignment lives on the recording

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 4 Q3
- Context: <two or three sentences on the problem and the forces>
- Decision: <one paragraph>
- Consequences: <bullets: what becomes easier, what becomes harder, what must now be maintained>
- Alternatives considered: <bullets with the reason each was not chosen>
```

ADRs are append-only. A reversed decision gets a new ADR whose `Supersedes:` names the old one, and the old one's status becomes
`Superseded by ADR-NNNN`.

## Materiality test

Update the docs when the work did **any** of these. Otherwise record "no material change" and move on.

| Changed | Update |
| --- | --- |
| Actor, use case, capability, non-goal | conceptual |
| Service, container, worker loop, queue, external dependency, data flow, state or transition, retry or lease rule | logical |
| Compose service, image, volume, mount, port, host unit, CI job, profile | physical |
| Table, column, constraint, index, status enum value, error code | data-model |
| API endpoint or payload, CLI command or flag, UI route, config key or default, metric or span name | interfaces |
| A choice between alternatives at stack or architecture level, or a reversal of an earlier one | new ADR |
| Install, backup, restore or troubleshooting step | runbook (lay a procedure out as the note at the top of `docs/runbook.md` says) |

Not material: refactors with unchanged behaviour, bug fixes inside existing behaviour, tests, copy or styling changes, dependency
patch bumps.

## Procedure

1. **List what changed.** `git diff --stat <base>` (or the tasks completed this session when there is no git history yet).
2. **Classify** each item with the materiality table. Be literal: a new config key is material even if small.
3. **Edit the matching doc sections.** Fix contradictions in place; never append "update:" notes under stale text. Regenerate the
   affected Mermaid diagram rather than patching one edge.
4. **Write an ADR** for each decision made, not for each change made. If the decision came from a questions round, cite the round.
5. **Update `docs/README.md`**: the index if files were added, and the "Last synced" line.
6. **Flip status lines** from `planned` to `implemented (M<N>)` when a gate task passes.
7. **Report** in the completion summary, one line: `Docs: updated conceptual, data-model; ADR-0009 added` or
   `Docs: no material architecture change (bug fix in the validator)`. Never omit the line.

## Gate checklist (paste into the gate task's UAT notes)

- [ ] Materiality test run against everything merged since the previous gate
- [ ] Each material item has a doc edit or an ADR
- [ ] Status lines flipped for what this milestone implemented
- [ ] `docs/README.md` "Last synced" updated
- [ ] Completion summary carries the `Docs:` line
