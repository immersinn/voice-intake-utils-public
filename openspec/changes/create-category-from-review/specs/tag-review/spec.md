## MODIFIED Requirements

### Requirement: Review actions
The reviewer SHALL be able to take these actions:

- **Accept** the suggested existing category (any bucket). Rejected with 422 `category_inactive` if that category is inactive.
- **Change** to a different active category (any bucket).
- **Accept new**: accept a proposed new category (`new` bucket only), editing its name, kind or description first if wanted. This
  creates the category with origin `suggested` at version 1 and assigns it.
- **Reject new**: reject a proposed new category (`new` bucket only) and assign an existing active category instead.
- **Create and assign** (`create_new`): on a pending `high` or `low` item, enter a name, kind and description and submit a single
  decision that creates an active category with origin `human` at version 1 and assigns it. The API SHALL require all three fields
  and SHALL reject this action for `new` items. Creation, version history, review, suggestion status and assignment SHALL commit
  together or not at all. The original suggestion and classifier history SHALL remain unchanged apart from suggestion status.
- **Discard** the recording (any bucket): any existing assignment is cleared, the recording is marked `discarded`, the suggestion is
  `reviewed`, and the recording is excluded from re-tagging. It can be un-discarded from the recording detail page, which does not
  restore the old assignment (round-4 Q1), marks the discard review as undone and queues a re-tag, so the recording returns to its
  review queue with a new pending suggestion.

Each action SHALL record `action`, the final category and its version (null for discard), `reviewer` (`REVIEWER_NAME`, default
`local`) and `reviewed_at`, SHALL set the suggestion to `reviewed`, and SHALL remove the item from the pending queues. Every decision
SHALL carry `expected_status = pending`.

Every action, discard included, SHALL also accept an optional "transcript problem" flag and a short note, and SHALL record `method`
(`single` for every decision made through `POST /review/items/{id}/decision`; `bulk` is written only by bulk accept), `transcript_issue`
(default false) and `note` (nullable). The note SHALL be stored in the database only and SHALL NOT appear in logs, spans or metrics.

The create-and-assign form SHALL use the existing category validation, display field errors, and leave the item pending on failure.
Canceling SHALL create no category. It SHALL not automatically re-tag other notes. Review controls SHALL prevent overlapping submissions;
a stale item SHALL return 409 and refresh the view without creating a category. Polling or navigation SHALL NOT submit entered fields
against a different item.

#### Scenario: Accept high-confidence suggestion
- **WHEN** the reviewer clicks Accept on a `high` item
- **THEN** the recording's assignment is the suggested category and the item leaves the queue

#### Scenario: Accept new category
- **WHEN** the reviewer accepts a proposed `project` category named "Home Renovation"
- **THEN** an active category with origin `suggested` is created at version 1, the recording is assigned to it, the review records `final_category_version = 1`, and the next classification run uses a new classifier version

#### Scenario: Create from high or low
- **WHEN** a reviewer submits name "Garden", kind `project` and a non-empty description on a pending `high` or `low` item whose best match is Journal
- **THEN** one active `human` category and its version-1 history row are created; the review records `create_new`, the new category and version 1 with `method = single`; the recording is assigned to it and the item leaves the queue
- **AND** the stored best match, confidence and classifier snapshot remain unchanged and no other note is automatically re-tagged

#### Scenario: Replace an earlier assignment
- **WHEN** an already-reviewed recording has a new pending `low` suggestion and the reviewer creates and assigns "Garden"
- **THEN** the new decision replaces the current assignment and preserves the earlier review in history

#### Scenario: Invalid or duplicate category
- **WHEN** the reviewer enters a reserved name, a case-insensitive duplicate of an active or inactive category, an empty or overlong name, an invalid kind, or an empty description
- **THEN** the API returns 422 with the appropriate existing field error, the UI shows it, and no category, history row, review or assignment is created or changed

#### Scenario: Concurrent name creation
- **WHEN** two pending items concurrently create a category with the same name differing only in case
- **THEN** at most one category and decision commit; the loser receives `duplicate_name` and its item remains pending

#### Scenario: Write fails after category creation
- **WHEN** a database error interrupts the decision after the category is inserted but before the review commits
- **THEN** the transaction rolls back the category and its history, the suggestion remains pending, and any prior assignment is unchanged

#### Scenario: Stale or canceled creation
- **WHEN** the reviewer cancels the form, or submits after another decision or completed re-tag has made the suggestion non-pending
- **THEN** cancellation makes no changes; a stale submission returns 409 and refreshes the UI; neither creates a category or changes the existing assignment

#### Scenario: Re-tag overlaps creation
- **WHEN** a create-and-assign decision and re-tag storage overlap on the same pending suggestion
- **THEN** their existing recording-then-suggestion lock order prevents deadlock; if re-tag wins the decision is stale, and if the decision wins it commits once without deleting either suggestion's history

#### Scenario: Form follows the selected item
- **WHEN** a queue poll or navigation changes the selected item while a create form contains unsaved text
- **THEN** that text is not submitted for the newly selected item and no category is created without a deliberate submission

#### Scenario: Wrong bucket
- **WHEN** the API receives `create_new` for a `new` item
- **THEN** it returns 422 and creates no category or review; Accept new remains available

#### Scenario: Catch-all name entered
- **WHEN** the reviewer edits a proposed category's name to `Other`
- **THEN** the API returns 422 with field error `reserved_name` and the UI shows it inline

#### Scenario: Discard
- **WHEN** the reviewer discards a 3-second test clip
- **THEN** the recording is `discarded`, has no assignment, leaves every queue, and `vi tag --all --pending-only` skips it

#### Scenario: Un-discard
- **WHEN** the reviewer un-discards that recording from its detail page
- **THEN** `discarded_at` is cleared, the discard review records `undone_at` and is shown as undone, a `tag` job is queued for its transcript, and once it runs the recording is back in a review queue with a new pending suggestion and still no assignment

#### Scenario: Concurrent edit
- **WHEN** an item was already reviewed (for example in another tab) and the reviewer submits an action on the stale view
- **THEN** the API returns 409 Conflict and the UI refreshes the item

#### Scenario: Transcript problem flagged
- **WHEN** the reviewer accepts a suggestion with the "transcript problem" box ticked and the note "the word 'Kubernetes' was heard as 'cooper nettys'"
- **THEN** the review row has `transcript_issue = true`, that note and `method = single`, the decision is otherwise unchanged, and neither the note nor its text appears in any log line, span or metric

#### Scenario: Decision without a flag
- **WHEN** the reviewer discards a clip and leaves the checkbox and the note empty
- **THEN** the review row has `transcript_issue = false`, `note = null` and `method = single`

#### Scenario: Create with review signals
- **WHEN** a reviewer creates and assigns "Garden" with a transcript problem flag and a private note
- **THEN** the review stores both signals, and the note text is absent from logs, spans and metrics
