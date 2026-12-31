## Context

The repository is private and `main` is its only published state internally. The `3dp-tracker` repository has the same need and a
plan for it (an allowlist, a scan, a deploy key, a public repository with generated commits); this design follows it. Three things
differ here:

- Tracked files hold personal data: three recordings, a recording log, and UAT files that quote transcripts.
- CI is expensive, so no workflow may run in the public repository, yet readers should see the workflow files.
- The articles are about the process, so the plans, specs and agent skills are wanted in public.

## Goals / Non-Goals

**Goals:**

- Publish what `main` holds, minus what is private, with one reviewed list deciding which is which.
- Make a mistake fail the publish, not reach the public.
- Keep every workflow definition visible and none of them running.

**Non-Goals:**

- Rewriting the private history or making the private repository public.
- Changing the existing CI jobs, apart from one short step in `secrets` (row 17).
- Taking contributions in the public repository. A change made there is overwritten by the next publish.
- Recognising private meaning in text. No scan can tell that a sentence came from a real note; the review of the file list does.

## Decisions

### D1. An allowlist, and excludes always win

`deploy/publish/manifest.txt` has one pattern per line, `!` for an exclude. An unlisted file stays private, so forgetting to
classify a new top-level folder is safe. Excludes win regardless of order, which removes the ordering mistakes of `.gitignore`-like
files. A pattern that matches nothing fails the build: a renamed private file would otherwise slip out from under its exclude. A glob that still matches other files does not notice
one rename, so UAT files are also refused by their title, whatever their name.

*Alternative:* a denylist. Rejected, since every new file would be public until someone noticed.

### D2. Build from the commit

The builder lists the commit with `git ls-tree` and reads blobs from git. The owner's working tree often holds an uncommitted
`raw-data/manifest.csv` and drafts; none of that can reach a snapshot. File modes from `ls-tree` identify symlinks and submodules
without following them.

### D3. Checks recognise content, not names

Audio is refused as binary content, whatever its extension. Findings name the file and rule only, since workflow logs are kept.
gitleaks runs on the finished folder with the version already pinned in the repository.

### D4. Actions is off in the public repository

The setting stops push, pull request, schedule and manual triggers together, and needs no edit to the files readers see.

*Alternatives:* another name for the public default branch (stops only the push trigger: the weekly scan follows the default
branch and the pull request triggers have no branch filter); an `if:` on every job (changes every file and runs still appear);
moving the files to another folder (readers would not see the real layout).

A deploy key cannot read the setting, so the publish run checks the public run count, which must be zero.

### D5. One workflow, two switches

GitHub starts a manual run only for a workflow that is already on `main`, so a "manual first, automatic later" workflow would need
two merges. Instead the push trigger is there from the start and its job is skipped until `PUBLISH_ON_MERGE` is `true`. The first
snapshot is reviewed before the merge with `make public-snapshot`, which runs the same builder.

### D6. The push

A script takes the snapshot folder, clones the public repository, replaces its tree, commits and pushes without force. It is
separate from the workflow so that tests can run it against a local bare repository.

```mermaid
flowchart LR
  M["merge to private main"] --> S{"PUBLISH_ON_MERGE?"}
  H["manual run"] --> B
  S -->|"true"| B["build from commit"]
  S -->|"unset"| X["skipped"]
  B --> C["content checks, gitleaks"]
  C -->|"finding"| F["fail, nothing pushed"]
  C --> D{"publish?"}
  D -->|"no"| A["artifact only"]
  D -->|"yes"| G["head of main? no public runs?"]
  G --> P["one commit on public main"]
```

### D7. Missing recordings

In a snapshot the recordings are absent on purpose; in the private repository their absence is a mistake. The real-audio tests
skip only where the marker `.public-snapshot` exists. The builder writes it into every snapshot and refuses a commit that has it.
(`raw-data/manifest.csv` was no use as the sign: the app writes that file in any install.)

## Risks / Trade-offs

- [Anything merged to `main` under an allowed path becomes public] → the allowlist, the content checks and the pull request; the
  runbook says so. New UAT files are excluded by pattern.
- [A private detail in prose passes every scan] → a full read of the selected files before the first publish, and the owner's
  approval of the list. Later merges rely on review.
- [A published commit cannot be recalled] → the first publish is manual, after approval.
- [The deploy key leaks] → it can write to the public repository only, is used in one step, and is replaced by the runbook's steps.
- [Actions is turned on later by accident] → the run-count check stops the next publish.

## Migration Plan

1. Create the public repository, turn Actions off, add the key and the rulesets (done 2026-12-30, nothing pushed).
2. Build the tooling on the phase branch; the owner approves the snapshot made by `make public-snapshot`.
3. Merge the change into `main`; run the workflow as a dry run, then with `publish`.
4. Verify a fresh clone and a run count of zero; set `PUBLISH_ON_MERGE` to `true`.

Rollback: unset `PUBLISH_ON_MERGE`; if content must go, delete the public repository or make it private.

## Resolved decisions

The user started the plan on 2026-12-30 without changing its defaults, after commenting on rows 3 and 4.

| # | Decision | Source |
| --- | --- | --- |
| 1 | The public repository is `immersinn/voice-intake-utils-public`. | plan default (user, 2026-12-30) |
| 2 | Always excluded: the three recordings, `raw-data/manifest.csv`, archived `uat-*.md`, the pasted Google-agent conversation, `plans/`. | plan default (user, 2026-12-30) |
| 3 | The real manifest stays private; `raw-data/manifest.example.csv`, with invented rows, is published. | user, 2026-12-30 |
| 4 | Workflow files are published and Actions is turned off in the public repository's settings, not worked around with another branch name. | user, 2026-12-30 |
| 5 | `AGENTS.md` and `.claude/` are published; of `openspec/`, the parts in row 19. | plan default (user, 2026-12-30), narrowed by row 19 |
| 6 | The owner's email stays in the copyright notice, README, licensing docs and `pyproject.toml`; archived records that quote the notice keep it too. | plan default (user, 2026-12-30) |
| 7 | Recording names such as `261107_1220` stay in docs and specs. | plan default (user, 2026-12-30) |
| 8 | After the first approved publish, each merge to `main` publishes. | plan default (user, 2026-12-30) |
| 9 | Automatic publishing is switched by the variable `PUBLISH_ON_MERGE`, not by a second pull request (D5). | agent, 2026-12-30 |
| 10 | `publish-public.yml` is published as well, and its job runs only in the private repository. | plan (user, 2026-12-30) |
| 11 | The `uat-*.md` exclude covers active changes as well as archived ones. | agent, 2026-12-30 |
| 12 | Two records with account plan, credit use and token scopes are excluded whole, since archived records are not edited; short mentions elsewhere stay. | round 1 Q1 (user, 2026-12-30) |
| 13 | `NOTICE` names OpenSpec (MIT) for the generated skills and commands, which are now redistributed. | agent, 2026-12-30 |
| 14 | The deploy key is a secret of the environment `public-publish`, which only `main` can use, so a changed workflow on a branch cannot read it. A CI dry run therefore needs `main`; `make public-snapshot` covers branches. | agent, 2026-12-30 |
| 15 | The accepted weaknesses in `docs/security.md` and the hardening records are published. The retros were approved too, then held back by row 19. | round 1 Q2, Q3 (user, 2026-12-30) |
| 16 | The default time zone becomes `UTC`; the recorder folder name and the example article topic stay. Tests: `tests/test_config.py`. | round 1 Q4 (user, 2026-12-30) |
| 17 | Every ready pull request, planning-only ones included, builds the snapshot and scans it for secrets, without a full CI run. The step is in the `secrets` job, not `workflows-lint`: that job always runs too and already has gitleaks. Test: `test_pull_requests_check_the_public_snapshot`. | round 1 Q5 (user, 2026-12-30); job (agent) |
| 18 | The `orjson` and `transformers` findings, and LangSmith forced off, come with this phase's pull request, not a separate one. | round 1 Q6 (user, 2026-12-30), then one pull request (user, 2026-12-30) |
| 19 | The list is more cautious than the approved table, since a file can be added later but not taken back. Published: agent skills, code, docs, specs, and each change's proposal, design, tasks and specs, each file kind named in the manifest. Private: question rounds, retros, review records, handoffs, phase and UAT plans, start prompts, the backlog. Test: `test_this_repository`. | user, 2026-12-30; which files (agent) |
| 20 | The archived design and task list keep the former default time zone. | user, 2026-12-30 |
| 21 | `tests/fixtures/README.md` stays private: it lists the names, times, sizes and hashes of the three recordings, as the private manifest does. Test: `test_this_repository`. | agent, 2026-12-30, under row 19 |
| 22 | `deploy/publish/check-snapshot.sh` alone builds and scans; the Makefile and both workflows call it. `ci-consistency.py` compares `publish-public.yml` and the `secrets` job with `deploy/publish/approved/`, so any edit needs the copy changed too. Test: `test_an_edit_to_what_publishes_needs_the_approved_copy_too`. | round 2 Q1 (user, 2026-12-30) |

## Open Questions

- None. Round 1 (`questions/round-1-what-becomes-public.md`, not published) is answered.
