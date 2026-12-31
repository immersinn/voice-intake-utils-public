## Context

The worker classifies against active categories, always naming a best existing category; a model-proposed new category takes precedence over confidence when choosing the `new` queue. Otherwise the threshold divides suggestions into `high` and `low`. Each suggestion stays pending until a decision or a successful re-tag supersedes it.

Review can accept the best category, change to an active category, or discard in any queue. Only the `new` queue offers Accept new, which creates a `suggested` category from the model proposal; a high/low item has no equivalent. The Categories page can create a `human` category separately, after which Change can assign it. Bulk acceptance is high-only and skips flagged items. A re-tag leaves an existing assignment in place until a later review.

The decision endpoint locks recording then suggestion, checks `expected_status`, creates or locks the final category, writes the review and assignment, and commits once. Names are unique case-insensitively across active and inactive categories; reserved catch-all names are forbidden. Notes are private telemetry-wise.

## Goals / Non-Goals

**Goals:** Make a reviewer-authored category and assignment available directly from high/low review, preserving the original model suggestion, validation and history.

**Non-Goals:** Change classifier output, thresholds or prompts; add automatic re-tagging; change bulk actions; assign multiple categories; directly edit an already-reviewed note without a pending suggestion.

## Decisions

The options below are **provisional defaults**, not user decisions. The plan and scenarios use them until round 1 (`questions/round-1-review-category.md`) is answered.

| Question | Default and rationale |
| --- | --- |
| R1.1 | Offer Create and assign on high and low only; the `new` queue retains its existing editable model-proposal flow. |
| R1.2 | Require the reviewer to enter name, kind and description; create with origin `human` and record a distinct `create_new` review action, distinguishing it from accepting a model proposal. |
| R1.3 | Reject a duplicate, including inactive names, with the existing field error; do not silently assign or reactivate the existing category. |
| R1.4 | Create and assign in one explicit submission; cancellation or failure creates nothing. Do not automatically re-tag other notes. |
| R1.5 | Limit the entry point to pending review items; already-reviewed recordings can be re-tagged first, preserving the existing review-history model. |

Use the existing decision endpoint with a new action and required full category fields. Reuse category validation and creation within its transaction; retain the existing lock order and status check. New categories have version 1 and a history row. Keep the model suggestion and its classifier snapshot intact; its original best category, confidence and bucket remain historical facts. `transcript_issue`, note, reviewer, timestamp and `method=single` work as for other single decisions. Refresh category and review queries after the mutation.

An alternative is separate category creation followed by Change, which already works, but leaves an orphan category if the second step fails. Reusing `accept_new` would blur model-proposed and reviewer-authored history.

## Risks / Trade-offs

- Concurrent review or re-tag could invalidate the item while the form is open → check status under the same locks before creating anything; test both orderings.
- Two users or tabs could create the same name → keep database uniqueness as the final arbiter, map the loser to the existing duplicate field error and roll back its decision.
- A new active category affects future classifier snapshots but not queued suggestions → explain this; no implicit costly model calls.
- A stale UI or double submit could create an unwanted category → one shared busy state, stale 409, atomic transaction and visible inline errors.
- Privacy and audit history could regress → retain existing note privacy, review fields and immutable classifier history; verify in API tests.

## Migration Plan

Extend the review-action enum and any relevant database constraint with an Alembic migration if needed; regenerate API types and update history display. Existing review rows and `accept_new` semantics remain unchanged. Before rollback, account for any new-action review rows: do not silently delete or rewrite audit history; a downgrade must refuse while incompatible rows exist or follow an explicitly approved preservation strategy.

## Open Questions

See round 1 (`questions/round-1-review-category.md`): queue scope, authorship and history, duplicate names, submission/re-tag behavior, and reviewed notes without a pending suggestion. The answers may change this plan; resolve them before implementation.
