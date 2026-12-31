# UAT: milestone <N> (<title>)

Related: `tasks.md` task <gate id> · Automated part and results: `phase-<N>-uat-plan.md` · Plan rows: design <rows>

Write what you saw under each **Answer:** line. Leave a line blank if the step passed as described. Anything surprising, slow or
confusing is useful feedback even if it is not a bug.

**Before you start.** <Where the stack runs and on which code; migrations applied; keys set.> The automated checks in
`phase-<N>-uat-plan.md` have already confirmed: <one line per suite: what it verified>. This file keeps only what needs a
person: <judgement calls>. Steps <1 to k> are the gate; <optional steps>.

<!-- Each step judges the change: is it right, clear, fast enough. Work the user does in normal use (deciding the review queue,
     accepting tags) is never a gate step (round 10 F4). -->
<!-- Step order: no step may use up what a later step needs. Say "do step X first" where the data forces an order. -->
<!-- Every item gets its own ready-to-paste command, with no placeholders (one command per span, row or recording).
     A table of items has a "Your answer" column. If the steps show data the agent may not read, the shape check of exactly
     what is displayed is done first and noted in the gate record. -->

---

## 1. <Short title>

<What to do, in the UI or the CLI, with the exact page or command.> <The judgement asked for: is it right, clear, fast enough?>

**Answer:**

---

## 2. <Table of items> (optional shape)

<One ready-to-paste command per row, in the row.>

| # | Command | What to judge | Your answer |
| --- | --- | --- | --- |
| 1 | `<full command>` | <the question> | |

---

## 3. <Re-check after fixes> (optional shape)

<!-- Name the rows to look at again, the one question to answer, and the possible answers. Answer in this file; no new file. -->

Rows to check again: <row numbers>. Question: <the one question>. Answer "agree", or "row N: still <X> because <reason>".

**Answer:**

---

## Anything else?

**Answer:**
