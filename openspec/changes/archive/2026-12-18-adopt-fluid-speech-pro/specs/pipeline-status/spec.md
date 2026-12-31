## MODIFIED Requirements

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

## ADDED Requirements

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
