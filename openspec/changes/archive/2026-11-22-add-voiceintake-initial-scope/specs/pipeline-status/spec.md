## ADDED Requirements

Shared names (status values, error codes, config keys) are defined in design D18 and used verbatim here.

### Requirement: Per-recording state on two axes
The system SHALL derive, for every recording, a **transfer state** and a **pipeline stage** from the recording, job, transcript,
tag-suggestion, review and assignment records, with no separately maintained copy (SQL view `v_recording_status`).
- Transfer state, first match wins: `failed` → `transferring` (`discovered`) → `archived` → `not_on_recorder` (origin `backfill`,
  `archive_path` null) → `archive_pending` (origin `device`, `archive_path` null).
- Pipeline stage, first match wins: `discarded` → `failed` (latest job of any kind is `failed`) → `transcribing` / `tagging` (a job of
  that kind is queued or running) → `tagged` (a `pending` suggestion exists) → `reviewed` (assignment set) → `transcribed` (a `done`
  transcript) → `transferred`.

#### Scenario: Derived stage
- **WHEN** a recording is `archived`, has a `done` transcript and a `pending` suggestion
- **THEN** the view shows transfer state `archived` and stage `tagged`, and the UI renders "tagged – awaiting review"

#### Scenario: Archive lags transcription
- **WHEN** a recording is `verified` with `archive_error` set and already has an assignment
- **THEN** the view shows transfer state `archive_pending` and stage `reviewed`

#### Scenario: Backfilled recording
- **WHEN** a recording has origin `backfill` and `archive_path` null
- **THEN** the view shows transfer state `not_on_recorder`, not `archive_pending`

#### Scenario: Re-review pending
- **WHEN** a recording has an assignment and a new `pending` suggestion from a re-tag
- **THEN** the view shows stage `tagged`, and the status page renders "tagged – re-review pending (currently Journal)"

### Requirement: Status / admin page
The UI SHALL provide a status page (`/`) that lists all recordings. Each row SHALL show the recording date (falling back to `pulled_at`
when `recorded_at` is null), source folder, transfer state, pipeline stage with timestamps, the latest `error_code` and message (if
any), and links to the raw audio, transcript, review item, recording detail and trace (Jaeger link only when `JAEGER_URL` is set).
The page SHALL show summary counts (`transferred`, `archive_pending`, `transcribed`, `tagging`, `tagged`, `reviewed`, `discarded`, `failed`, and
failures by `error_code`), and SHALL support filtering by stage, transfer state, `error_code` and folder.

#### Scenario: Summary counts
- **WHEN** the status page loads
- **THEN** it shows the counts above, each equal to the corresponding `GET /stats` value

#### Scenario: Filter to failures
- **WHEN** the user filters to stage `failed`
- **THEN** only recordings whose latest job is `failed` are listed, each with its `error_code` and message

### Requirement: Retry failed stages
The status page, the API (`POST /recordings/{id}/retry {stage}`) and the CLI SHALL allow retrying a failed `transcribe` or `tag` job.
Pending on-device archives SHALL NOT be retried from the UI or API. They retry automatically on the next transfer run, and the status
page SHALL show them as "archive pending – reconnect the recorder".

#### Scenario: Retry failed tagging
- **WHEN** the user clicks Retry on a recording whose latest `tag` job is `failed`
- **THEN** that job is re-queued (`status = queued`, `attempts` reset to 0, `last_error` kept) and the row updates to stage `tagging`

#### Scenario: Archive pending
- **WHEN** a recording is `verified` with `archive_error` set
- **THEN** the status page shows "archive pending – reconnect the recorder" with no retry button, and the next transfer run retries the move

### Requirement: Recording detail page
The UI SHALL provide `/recordings/:id` showing the recording's original name, device path and archive path, a timeline of transfer,
transcription, tagging and review events with timestamps and error codes, the audio player, the rendered current transcript, every
suggestion and review in history, the current assignment with an un-discard action when discarded, and trace links.

#### Scenario: Open a recording
- **WHEN** the user opens a reviewed recording
- **THEN** the page shows its original name, device path, archive path, the transcript, every suggestion with its bucket and status, every review, and the current assignment

### Requirement: Transfer run history
The UI SHALL provide `/transfers`, linked from the status page, listing transfer runs (`GET /transfers`) with start and end times,
counts, final status and trace link, and expanding to the per-file outcomes of a run (`GET /transfers/{id}`) with links to the affected
recordings. The page SHALL show the `vi transfer` command to copy; there is no "Transfer now" button in this change.

#### Scenario: Partial run shown
- **WHEN** a run ends with status `partial`
- **THEN** it appears in the history with its `archive_failed` count, and expanding it lists each item with its outcomes and a link to its recording

### Requirement: Live updates
The status page SHALL poll `GET /recordings` and `GET /stats` every `UI_POLL_S` (default 5 s) while any job is `queued` or `running`,
and every 30 s otherwise.

#### Scenario: Progress visible
- **WHEN** a transcription finishes while the status page is open
- **THEN** the row updates within `UI_POLL_S` without a manual reload
