# tag-review Specification

## Purpose
Let the user accept, change or discard each category suggestion in the web UI and API, and keep the categories and their history. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).

## Requirements
### Requirement: Category assignment is the result of review
Each recording SHALL have at most one current category assignment (`recordings.category_id`, `category_version`, `assigned_review_id`,
`assigned_at`). A review decision SHALL set it in the same transaction as the `reviews` row. A later decision on a newer suggestion for the
same recording SHALL replace it. A recording with an assignment is `reviewed`; the assignment is the value downstream workflows read.

#### Scenario: Assignment written
- **WHEN** a reviewer accepts a suggestion of Journal (version 2) for recording R
- **THEN** `recordings.category_id` is Journal, `category_version = 2`, `assigned_review_id` is the new review, and R's stage is `reviewed`

#### Scenario: Assignment replaced
- **WHEN** R later gets a new suggestion (re-tag) and the reviewer changes it to Article
- **THEN** R's assignment becomes Article with that decision's review ID, and both review rows remain in history

### Requirement: Review queues
The system SHALL present `pending` tag suggestions in three queues: **High confidence**, **Low confidence** and **Suggested new
category**. Each queue SHALL show its count. Items SHALL be ordered by `recorded_at` ascending (nulls last, then by `pulled_at`).
Items whose recording already has a category assignment SHALL carry the flag "already reviewed as <category>"; items whose suggested
category was edited after the suggestion SHALL carry the flag "category edited since this suggestion" (see `note-tagging`).

#### Scenario: Queue contents
- **WHEN** there are 3 pending `high`, 2 pending `low` and 1 pending `new` suggestions
- **THEN** the review page shows three tabs with counts 3, 2 and 1, and each tab lists only its bucket's pending items

### Requirement: Review item detail
Each review item SHALL show the recording date and source folder, the suggested category and its version, confidence, rationale and
alternatives, the exact transcript excerpt the classifier saw (the first `n_chars` of the transcript per the suggestion's classifier
version), a link to the full transcript, the current assignment if any, and an audio player for the source recording streamed from
`GET /recordings/{id}/audio`.

#### Scenario: Open an item
- **WHEN** the reviewer opens an item
- **THEN** all of the above fields are visible, and the audio plays from the API

### Requirement: Review actions
The reviewer SHALL be able to take these actions:
- **Accept** the suggested existing category (any bucket). Rejected with 422 `category_inactive` if that category is inactive.
- **Change** to a different active category (any bucket).
- **Accept new**: accept a proposed new category (`new` bucket only), editing its name, kind or description first if wanted. This
  creates the category with origin `suggested` at version 1 and assigns it.
- **Reject new**: reject a proposed new category (`new` bucket only) and assign an existing active category instead.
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

#### Scenario: Accept high-confidence suggestion
- **WHEN** the reviewer clicks Accept on a `high` item
- **THEN** the recording's assignment is the suggested category and the item leaves the queue

#### Scenario: Accept new category
- **WHEN** the reviewer accepts a proposed `project` category named "Home Renovation"
- **THEN** an active category with origin `suggested` is created at version 1, the recording is assigned to it, the review records `final_category_version = 1`, and the next classification run uses a new classifier version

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

### Requirement: Bulk accept of high-confidence items
The system SHALL offer a bulk "Accept all shown" action on the High confidence queue only, SHALL require confirmation, and SHALL skip
flagged items (edited category or already reviewed), reporting how many were skipped. Each review a bulk accept writes SHALL record
`method = bulk` (with `transcript_issue = false` and no note), so that a considered single accept can be told apart from a bulk one.

#### Scenario: Bulk accept
- **WHEN** the reviewer confirms bulk accept on 12 high items of which 2 are flagged
- **THEN** the 10 unflagged items are accepted in a single transaction (or none if any fail), each of the 10 review rows has `method = bulk`, and the response reports 2 skipped

### Requirement: Review API
All review actions SHALL be available through the REST API (`GET /review/summary`, `GET /review/items`, `GET /review/items/{id}`,
`POST /review/items/{id}/decision`, `POST /review/bulk-accept`, `POST /review/items/{id}/retag`, `POST /review/retag-flagged`).
The UI SHALL hold no business logic beyond presentation.

#### Scenario: API parity
- **WHEN** a review decision is posted directly to the API
- **THEN** the outcome is identical to performing the action in the UI

