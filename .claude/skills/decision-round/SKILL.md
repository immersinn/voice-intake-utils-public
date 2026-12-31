---
name: decision-round
description: Run a question-and-answer round with the user through a Markdown file in questions/, then fold their answers back into the OpenSpec plan. Use when there are open decisions to put to the user, or when the user says they've answered a questions file ("see answers", "see responses", "update plan accordingly").
---

Decisions are made in rounds. The agent writes a questions file, the user answers inside it, and the agent folds the answers into
the plan and calls out follow-ups. This skill wraps OpenSpec's update step without replacing it.

## Mode A: write a round

1. **Collect only real decisions.** A design choice goes in the round: how the product behaves for the user, an interface, the
   data model, a dependency, configuration, a model parameter, security or privacy, cost, anything hard to reverse. An
   implementation choice does not: check what fits the existing code and do a quick search for current best practice, then decide
   it, record it as "(agent, <date>)" and list it in the reply under **Decided for you**. Ask about it only if it is still unclear
   after both, with your reasoning so far (AGENTS.md, "Questions and decisions"). Facts you can look up are not questions. Neither
   is housekeeping (renaming a memory file, tidying a script) or a reviewer's edge case that needs no change now. When a question
   rests on something the user wrote, quote their words, and ask which reading they meant if it can be read two ways. In M4, 9 of
   17 questions were answered with the default alone, and the user asked to stop getting minutiae.
2. **Choose the location and name:**
   - If a change is being refined, use `openspec/changes/<change>/questions/round-<N>-<topic>.md`. The folder is archived with the
     change, and OpenSpec's validate and archive commands ignore it.
   - If no change is clearly in play (early exploration, or a question that spans changes), use the top-level `questions/round-<N>-<topic>.md`.
     Move such a round into the change's `questions/` folder once a change exists, and update any references to it.
   - A process retro goes in `questions/retros/` (`phase-work-retro`) and stays there: retros span changes and never move into
     a change folder.
   - Number rounds per folder: N is one more than the highest round already in that folder.
3. **Use this structure:**

   ```markdown
   # <Title> — Round N

   Related: `<change path>` · Round N-1: `<previous file>`

   Write your answer under each **Answer:** line. Leave it blank to accept the default.

   ## Decisions so far

   Each line restates a decision as it now stands in the plan (design table row in brackets). Correct any that is wrong under
   its **Veto:** line; a blank line means it stands. To reopen a decision not listed here, add a line naming its design row.

   - R<N-1>.<q> [row <r>]. <One plain sentence, no options or rationale, e.g. "Each phase merges into the spec branch; `main` gets one PR per change.">
     **Veto:**

   ---

   ## 1. <Short topic>

   <One or two sentences of context: what's at stake and why it matters.>

   - (a) <option>
   - (b) <option>

   **Default:** (a). <one-line reason, if it isn't obvious>

   **Answer:**

   ---

   ## Anything else?

   **Answer:**
   ```

   - Put the recommended option first and make it the default.
   - **Decisions so far** lists every decision the previous round recorded (including defaults applied to blank answers) and
     any older decision the next piece of work depends on, one plain sentence each, written from the plan as it is now rather
     than from the question that produced it. Ids are `R<round>.<question>` (never the design's `D<n>`, which names something
     else), each with its resolved-decisions row in brackets. It is the user's chance to veto a decision before it drives more
     work. Omit the section only in round 1.
   - Correct earlier mistakes openly at the top of the relevant question (for example "Correction from round N").
   - Keep each question independent so it can be answered in any order.
   - **A primer first when files or components interact** (round 8 F7, user, 2026-12-12). When a question is about how files or
     components interact (which file holds what, what writes it, what happens on a re-run), open it, before the options, with
     four lines: what exists, who writes it, what goes wrong, and one worked example with fake values. A question that was
     rejected once for being unclear cost two prompts and a walkthrough document written after the fact.
   - **State the facts a question rests on** (round 9 F4). Each question names the facts its options depend on, with the
     command or file that showed them (for example the size of a cache, from `du -sh <path>`; where the data lives, from
     `docs/architecture/physical.md`). A question that rested on an unchecked number was withdrawn after the user had read
     it. Design questions always go in a round file, even a single one; chat only points to the file.
4. **Make the plan already use the defaults**, and say so in the file. A round should never block work.
5. **Tell the user** the file path and give a one-line summary of each question.

## Mode B: fold in answers

1. **Re-read the answers file from disk.** The user edits it directly, and other agents may have changed it. Look for it in the
   change's `questions/` folder first, then in the top-level `questions/`.
2. **Interpret each answer:**
   - A blank answer means the default. Keep a list of these: they are reported separately (step 6) and restated in the next
     round's **Decisions so far**.
   - A **Veto:** line with text is an answer too: the earlier decision is reopened and the user's text is applied in its
     place, with the same care as any other answer.
   - Watch for answers that rest on a wrong assumption (for example "(b), assuming that's what you used"). If the assumption
     is false, say so and re-ask in the next round; don't silently apply it.
   - Watch for answers that are questions back to you (for example "do we even need X?"). Answer them with a recommendation
     and your reasoning. Apply the recommendation if it's clearly what the user is leaning towards; otherwise ask.
   - If the user offers two alternatives, pick one, say which and why, and list it as a follow-up.
3. **Apply the decisions to every affected artifact.** Follow the `openspec-update-change` skill for the edits, with these additions:
   - The user asked for the update, so apply edits directly and summarize them, rather than confirming each one.
   - Search the whole change for terms the decision retires (for example a removed field or a replaced library) and update every hit.
   - Check every artifact layer: proposal, specs, design (including diagrams, data model, API and UI tables), tasks and `openspec/config.yaml` context.
   - A decision can invalidate something elsewhere (for example "no UI button" means the API can't trigger the action either).
     Look for these knock-on effects and fix them.
   - If a decision adds or changes behaviour, run the `test-planning` skill on the affected requirements and add its scenarios
     and test tasks in the same pass. A design question it finds goes into the next round, not silently into the plan.
4. **Record the decisions** in the design's resolved-decisions table (one row each, noting the round), and replace the design's
   Open Questions section with what's still open. A row that states how code behaves names the test that pins it, written in
   the same commit as the code (round 5 F2).
5. **Run the `spec-review` skill** on the change.
6. **Report to the user:**
   - what changed, grouped by decision;
   - **defaults applied**: every question left blank, with the default that was applied, one line each. Put this in the reply
     itself, not only in the file or the design table; a silently applied default is the easiest decision to miss;
   - any vetoes applied, and which earlier decisions they replaced;
   - any knock-on fixes you made that they didn't ask for;
   - any assumptions you made;
   - follow-up questions. Only write a new round file if there are real follow-ups; small points can go in the reply and the design's Open Questions.

## Guardrails

- Never edit the user's answers. Only append a "Resolved" note if asked.
- Never edit implementation code in this skill. Point to `/opsx:apply` instead.
- Re-read a file right before editing it. Other agents may be working in the same files. Don't revert changes you didn't make.
