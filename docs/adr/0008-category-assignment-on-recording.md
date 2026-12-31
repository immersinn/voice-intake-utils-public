# ADR-0008: Category assignment stored on the recording

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 4 (plan review; resolved decisions 14 and 15)
- Context: The current category of a note must live in exactly one place so that re-tagging never silently reopens a reviewed note, and so the Status page and queues agree.
- Decision: `recordings.category_id`, `category_version` and `assigned_review_id` (plus `assigned_at`) hold the current assignment; only reviews write them. Re-tagging creates new suggestions but leaves the assignment untouched, flagging the item "already reviewed" in the queue. Discard sets `discarded_at` and clears the assignment in the same transaction; un-discard does not restore it. A `CHECK` keeps `category_id` and `category_version` null together.
- Consequences:
  - One source of truth; the pipeline stage `reviewed` is derived from it in `v_recording_status`.
  - Review writes touch the recordings row in the same transaction as the review and suggestion.
  - Category edits flag pending suggestions but never change assignments; assignments keep the category version they were decided at.
- Alternatives considered:
  - Deriving the current category from the latest review: re-tagging and discards complicate the query and risk silent reopening.
  - Storing the category on the suggestion: suggestions are superseded and are not the decision.
