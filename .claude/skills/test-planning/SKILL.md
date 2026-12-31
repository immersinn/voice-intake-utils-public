---
name: test-planning
description: Plan positive and negative test scenarios, edge cases and interactions up front, so each becomes a targeted automated test. Use while proposing, updating or folding decisions into an OpenSpec change that adds or modifies behaviour (API, worker, CLI, UI, migration, telemetry) or builds tooling that decides something (a safety guard, a CI or licence gate, a consistency check, a preflight), before tasks are written, and when a review or UAT finding suggests a scenario the plan never had. Skip doc-only changes and tooling that decides nothing.
---

Bugs get through when nobody planned a test for them. In milestone 3 GitHub Copilot found 17 defects that the spec never named a
scenario for: a selection that drifted when a poll shifted the queue, two decisions fired at once, a backfill that ignored an older
lifecycle. Each one would have been a short automated test if someone had written the scenario during planning.

This skill adds that step to planning. It produces scenarios and test tasks. It is not a checklist to answer in full.

## When to run it

Run it for every requirement that is new or changed and touches behaviour: an API endpoint, a worker step, a CLI command, a UI
screen or control, a migration or backfill, a metric, span or log line.

Run it too for tooling that decides something: a safety guard (a test suite that must never reach the live stack), a CI or
licence gate, a consistency check, a preflight that says "ok". In M4, 10 of 18 Copilot findings were in such tooling, and two
of them came back after a first fix had closed only the example.

Skip it for changes that only touch docs or comments, for tooling that decides nothing, and for a plan edit that doesn't change
what the system does (a renamed section, a fixed link). Say "no behaviour change, test planning skipped" in the reply so the skip
is visible.

## The procedure

For each new or changed requirement:

1. **Positive scenarios.** What should work, including the usual path and the common variants. One `#### Scenario:` each.
2. **Negative scenarios.** Invalid input, a conflict with current state, a refusal, a failure partway through. Name the exact
   response or state the user ends up in (an error code, a 409, the item still pending).
   Every validator of an input file gets one scenario per field with the field removed, one with a wrong type and one with an
   unknown extra key (a missing field and a null are different cases). Every number that is shown and also used for a decision
   gets one test that the shown and the deciding value agree on a tie, with both taken from the one function (round 8 F2: a
   report rounded half-even for display and half-up for ranking).
   Every sentence in the plan that says a signal is emitted, or not (a span, a metric, a log line), gets a scenario and a test
   (an in-memory exporter, or a check of which providers are set up). A claim no test can back is removed from the spec and
   the docs (round 7 F5: a spec said `vi compare tag` exported tagging telemetry; nothing did).
3. **Walk the lenses below.** For each requirement, note the two or three that apply and skip the rest. A lens that gives you a
   scenario is worth keeping; a lens that gives nothing is not worth writing about.
4. **Write the scenarios into the spec** as `#### Scenario:` blocks with WHEN and THEN lines, under the requirement they test.
   Use concrete values, not "an item" and "a state".
5. **Write test tasks in `tasks.md`**, next to the behaviour task they cover. If `tasks.md` does not exist yet (during
   `openspec-propose`, while specs are written), do not create it: OpenSpec treats an artifact as done once its file
   exists, so an early `tasks.md` ends the propose loop before the real checklist is generated. Keep the list and add it
   when the tasks artifact is written. Each test task names its level:
   - unit (pure code, no database);
   - API (FastAPI test client with the database);
   - UI (Vitest and Testing Library);
   - live suite (`make test-live`, read-only on the running stack);
   - Playwright e2e (`make e2e`, or the UAT walkthrough library);
   - UAT walkthrough (a human step).
6. **List the human-only judgement calls separately**, for example whether wording is clear or a layout feels right. These go
   into the UAT file. Everything else that a person would check by hand should be a test at one of the levels above.

## The lenses

Prompts for thinking. Each has a question and an example from milestone 3.

1. **State that changes under the user.** Does the screen refetch or poll? What if an item moves, leaves or is replaced while
   the user is acting? Snapshot what was shown at click time. *Example: bulk accept read the live list instead of the items on
   screen; the auto-shown first item wasn't remembered, so a poll swapped it and dropped a half-typed note.*
2. **Concurrent or overlapping actions.** What if two mutations hit one entity, or the worker and the API touch the same row? Is
   there one busy state and one lock order? *Example: a single decision and a bulk decision ran together; an editor opened while
   a save was pending. Also: a job or request holds a reference (an id, a file read) to a record that is replaced before it
   finishes: requeue, retry, terminal failure, read after the lock is released (round 9 F3; four defects of one mechanism in
   the re-transcription path).*
3. **Lifecycle and reversal.** What do undo, redo and re-runs do? For a migration, which real sequences exist in the data today,
   and is there a test row for each? *Example: the backfill missed discard, un-discard, re-tag, discard.*
4. **History versus current state.** Does a historic view join a table that can change? *Example: history rows showed the
   current category name, not the name at the stored version. Test: rename, then read the history.*
5. **Failure paths and what they expose.** What happens on an error, a retry or a partial write? Does any user text reach a log,
   a span, a metric or an error message? *Example: a transcript fragment leaked through an exception message. Test: a poisoned
   parameter on each error path.*
6. **Keyboard and accessibility.** Does a shortcut or focus change need a test? *Example: single-key shortcuts broke WCAG 2.1.4;
   where does focus go after an action?*
7. **Test-harness honesty.** Does a skip name its condition, and do waits use a condition and not a timer? *Example: a helper
   skipped the whole suite on any non-200 response and hid real errors.* A new or changed suite that runs against a stack is
   run three times locally before it joins CI (`--repeat-each=3` for Playwright, a loop for `make test-live`). A time or speed
   bound reads its CI headroom from an environment variable and keeps the strict value as the local default
   (`VI_LIVE_MAX_RTF`). Host ports stay below the kernel's ephemeral range (`throwaway-stack.sh` checks). *Example: four `e2e`
   flakes in M4: a read before a 30 s export, a stale poll, a speed bound on a shared runner, a port taken by an outgoing
   connection.*
8. **Data safety.** Does it touch real data or the recorder, and is it safe to run twice? Prefer fixtures and a fake device.
9. **Records consistency.** Do the paths the plan names exist, and do the gate record, `tasks.md` and the PR body agree?
10. **Guard bypass.** Does the check recognise the thing by what it is (a resolved path, Compose labels, the installed
    package's path, the head SHA) or by how it is written? Negative scenarios: another spelling, case, port or alias, a rename,
    a nested copy, a symlink. *Example: the walkthrough's live-stack guard compared URL strings (`LOCALHOST` passed), then
    ports (a non-default live port passed); the licence check matched packages by name, so a nested copy hid an unlicensed one;
    the history check looked for added files, so a renamed `.env` slipped through.*
11. **File and record readers.** Does the code read data from disk that another program or an older version wrote (run files,
    JSON, CSV)? Each kind of malformed input is a test, for every field the reader takes, not for one example: a missing key, a
    wrong type, `null`, a bool where a number belongs, NaN and ±infinity, an empty list, an id that does not match its folder or
    a sibling file, and a shape that differs from a sibling (counts, bounds). A malformed file excludes only its own record when
    the reader works per record. Derived files must match what they were made from (an id, a run, a fingerprint): a file from
    another run, or from before a model or span changed, is refused, not read. For a file a person edits, a moved or hidden
    field still counts as filled, so regeneration never overwrites it (round 6 F3). A path built from a value read in a file
    (a key, an id, a name) goes through one shared, tested helper per package that refuses anything leaving its folder
    (absolute, `..`, a separator, NUL, a linked folder), and the reader has a test for a bad name (round 7 F4). *Example: the `metrics` reader's validation was fixed one case per review round (a segment that
    is not an object, shifted bounds, a non-number word timestamp, NaN, a `run.json` from another run): three extra Copilot
    rounds.*

## What it leaves behind

- New `#### Scenario:` blocks in the specs, under the requirement each one tests.
- Test tasks in `tasks.md`, each with a named level, placed beside the behaviour task.
- Human-only judgement calls listed in the UAT file or in the task that owns the gate.

Then run `openspec validate <change> --strict` and the `spec-review` skill ("Tasks cover specs": each requirement has a task that
builds it and one that tests it).

## Report to the user

Keep it short:

- new scenarios, grouped by requirement, one line each;
- test tasks added, with their levels;
- the judgement calls left for UAT;
- design questions found along the way.

A scenario can expose a choice the plan never made: what happens to a note when the item it belongs to leaves the queue, say.
Don't decide it silently. Put it to the user with the `decision-round` skill. The plan uses the round's default meanwhile, as
that skill requires, and the scenario follows the default.

## Guardrails

- Planning artifacts only. Don't write test code here; that is `/opsx:apply`.
- Don't add scenarios for behaviour the requirement doesn't have. If a lens shows a gap in the requirement, report it.
- Don't pad. Five scenarios that each become a real test are better than fifteen that restate one.
