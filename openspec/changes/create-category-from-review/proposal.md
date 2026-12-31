## Why

The classifier always selects a best existing category, even for a weak fit. When it does not propose a new one, review offers no direct way to create a better category and assign the note in one decision.

## What Changes

- Let the reviewer create and assign a category while deciding a pending high- or low-confidence suggestion, without changing the model's suggestion.
- Preserve category validation, review history, single-assignment semantics and concurrency protections; make creation and assignment atomic.
- Use the provisional defaults in the decision round (`questions/round-1-review-category.md`) throughout this plan. They are open to the user's correction before implementation.
- Keep classifier prompts, confidence buckets, bulk acceptance and automatic re-tagging unchanged.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `tag-review`: Create and assign a human-defined category during review, including validation, history and stale-decision handling.
- `note-tagging`: Extend the definition of a human-origin category to include one created during review.

## Impact

The review API, review UI, category creation and decision history are affected. The decision action and generated API types may change; a migration may be needed depending on the existing action constraint. No new dependency or model call is planned.
