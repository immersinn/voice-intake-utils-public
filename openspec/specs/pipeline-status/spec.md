# pipeline-status Specification

## Purpose
Show where every recording is in the pipeline, with counts, failures and retries, in the API, the CLI and the status page. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).
## Requirements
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
A failed `transcribe` job SHALL be retryable when the recording has no `done` transcript or only an outdated one (a failed
re-transcription); it SHALL be refused with 409 `stale_status` when the recording's `done` transcript is current.
Pending on-device archives SHALL NOT be retried from the UI or API. They retry automatically on the next transfer run, and the status
page SHALL show them as "archive pending – reconnect the recorder".

#### Scenario: Retry failed tagging
- **WHEN** the user clicks Retry on a recording whose latest `tag` job is `failed`
- **THEN** that job is re-queued (`status = queued`, `attempts` reset to 0, `last_error` kept) and the row updates to stage `tagging`

#### Scenario: Retry a failed re-transcription
- **WHEN** the user clicks Retry on a recording whose re-transcription failed and whose `done` transcript is outdated
- **THEN** the `transcribe` job is re-queued and the row updates to stage `transcribing`, while the outdated transcript stays readable on the detail page

#### Scenario: Retry refused for a current transcript
- **WHEN** `POST /recordings/{id}/retry {stage: transcribe}` names a recording whose `done` transcript is current and whose latest `transcribe` job is `failed`
- **THEN** the API answers 409 `stale_status` and no job changes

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

### Requirement: Worker status
The worker SHALL record its status in the database: when it started, when it was last seen, the model identity it runs and its
speech-to-text state (`starting`, `ready`, `model_missing` or `config_error`), refreshed at least every 5 minutes and as soon as the state
changes, with no transcript text and no file paths. A failed status write SHALL be logged and retried on the next refresh and SHALL
NOT stop the worker. `GET /api/health` SHALL return a `worker` object with `state` (`ok` when seen within 11 minutes, `stale` when
seen before but not within 11 minutes, `never_seen`), `last_seen_at`, `stt_model_name`, `stt_model_version` and `stt_state`, and SHALL keep
HTTP 503 for a database failure only. It SHALL no longer return `stt_model_cached`. The status page SHALL fetch `GET /api/health` on its
existing polling schedule and SHALL show a banner when the worker's `state` is not `ok` or its `stt_state` is not `ready`, and none
otherwise.

#### Scenario: Healthy worker
- **WHEN** the worker started 10 minutes ago, created its engine and last wrote its status 4 minutes ago
- **THEN** `GET /api/health` returns `worker.state = ok`, `stt_state = ready`, `stt_model_name = FluidVoice-Labs/fluid-speech-pro-onnx`, `stt_model_version = rev:fa588e9f87f1b9ad`, and the status page shows no worker banner

#### Scenario: Worker stopped
- **WHEN** the worker container was stopped and its last status write is 12 minutes old
- **THEN** `GET /api/health` answers 200 with `worker.state = stale` and the last `last_seen_at`, and the status page shows "worker not running: new recordings wait in the queue"

#### Scenario: Worker never started
- **WHEN** the database has no worker status row (a fresh stack before the worker's first write)
- **THEN** `GET /api/health` returns `worker.state = never_seen` with null fields, and the status page shows the not-running banner

#### Scenario: Model missing
- **WHEN** the worker runs but its model folder is missing, so engine creation fails with `model_missing`
- **THEN** `worker.state = ok` and `stt_state = model_missing`, and the status page shows "worker cannot transcribe: model_missing"

#### Scenario: Engine still starting
- **WHEN** the worker has started and its engine is being created
- **THEN** `stt_state = starting` and the status page shows the cannot-transcribe banner until the state becomes `ready`

#### Scenario: Fake engine on a throwaway stack
- **WHEN** the worker runs with `STT_ENGINE=fake`
- **THEN** `stt_state = ready` and `stt_model_name = fake`, and no banner shows

#### Scenario: Status write fails
- **WHEN** one status write raises a database error
- **THEN** the worker logs it without the connection string, keeps processing jobs, and the next 5 s tick retries the write rather than waiting 5 minutes

#### Scenario: Written on the interval, not every tick
- **WHEN** the worker stays `ready` and 4 minutes 55 s have passed since its last status write
- **THEN** it has written nothing more, and it writes `last_seen_at` once 5 minutes have passed

#### Scenario: State change written at once
- **WHEN** the engine state changes from `starting` to `model_missing` 30 s after the last status write
- **THEN** the row holds `model_missing` straight away, and the status page shows the cannot-transcribe banner on its next poll

#### Scenario: Just inside the threshold
- **WHEN** the last status write is 10 minutes old (one missed write)
- **THEN** `worker.state = ok` and no not-running banner shows

#### Scenario: Database down
- **WHEN** the database probe fails
- **THEN** `GET /api/health` answers 503 with `db = error`, and `worker` is null rather than a stale guess

#### Scenario: Old field gone
- **WHEN** a client reads `GET /api/health`
- **THEN** the response has no `stt_model_cached` key, and `ui/openapi.json` matches the response model

#### Scenario: Status carries no text
- **WHEN** the `worker_status` row and the health response are inspected after a transcription with a poisoned transcript
- **THEN** neither holds any transcript text or file path

