## ADDED Requirements

Shared names (status values, error codes, config keys, metric and attribute names) are defined in design D18 and used verbatim here.

### Requirement: Local transcription of verified recordings
The system SHALL transcribe each recording whose status is `verified` or `archived` and which has no transcript in status `done`.
Transcription is normally driven by the `transcribe` job queued when a recording becomes `verified`; `vi transcribe --pending`
SHALL additionally sweep for eligible recordings that have no `transcribe` job at all; recordings whose job failed are retried
explicitly (`vi transcribe --recording <id>`, the API or the status page), and the sweep reports how many it skipped (round 8 Q3). A recording that already has a `done` transcript
SHALL NOT be transcribed again in this change (round-4 Q3). Speech-to-text SHALL run entirely inside the worker container on the
local machine (CPU). Audio SHALL NOT be sent to any external service.

#### Scenario: New recording transcribed
- **WHEN** a recording becomes `verified`
- **THEN** a `transcribe` job is queued and, once processed, a transcript with status `done` exists for it

#### Scenario: No network for STT
- **WHEN** the worker runs with outbound network disabled and the model files are present in the model cache
- **THEN** transcription still succeeds

#### Scenario: Sweep finds a missed recording
- **WHEN** a `verified` recording has no transcript and no `transcribe` job (for example after a manual DB fix)
- **THEN** `vi transcribe --pending` queues a job for it

#### Scenario: Sweep leaves failed recordings alone
- **WHEN** a `verified` recording's latest `transcribe` job is `failed`
- **THEN** `vi transcribe --pending` queues nothing for it and reports it as skipped

#### Scenario: Already transcribed
- **WHEN** the user runs `vi transcribe --recording <id>` for a recording with a `done` transcript
- **THEN** the command exits 2 with "already transcribed" and no job is queued

### Requirement: Configurable engine with a Parakeet default
The system SHALL run speech-to-text behind an `SttEngine` interface, so the engine and model can be changed through configuration
(`STT_ENGINE`, `STT_MODEL`); a change applies to recordings transcribed after it. The default SHALL be NVIDIA **Parakeet-TDT 0.6B v3**
(ONNX, int8) via sherpa-onnx on CPU with `STT_THREADS` threads. Audio longer than `STT_CHUNK_MAX_S` (default 30 s) SHALL be split on silence (VAD) and stitched back with
timestamps relative to the start of the whole recording. `engine`, `model_name` and `model_version` SHALL be
stored on every transcript, and `language` when the engine reports one (Parakeet via sherpa-onnx reports none, so it is null; round 8 Q1). Comparing engines (for example against Whisper `large-v3-turbo`) is out of scope for this change.

#### Scenario: Default model
- **WHEN** no model is configured
- **THEN** Parakeet-TDT 0.6B v3 is used, and the transcript records `engine = parakeet`, `model_name = nvidia/parakeet-tdt-0.6b-v3` and the model file revision in `model_version`

#### Scenario: Long recording
- **WHEN** a 15-minute recording is transcribed
- **THEN** the audio is segmented on silence, every segment is transcribed, and segment timestamps are relative to the start of the whole recording

#### Scenario: Engine switched
- **WHEN** `STT_MODEL` is changed and the worker restarted
- **THEN** recordings transcribed afterwards record the new model, and existing `done` transcripts are untouched

### Requirement: Markdown transcript output
The system SHALL write each current transcript to `transcriptions/<recording_id>.md`, matching the raw-data file name, with YAML
front matter (`recording_id`, `original_name`, `device_path`, `recorded_at`, `duration_s`, `engine`, `model` (= `model_name`),
`model_version`, `language`, `created_at`). The body SHALL contain timestamped segments (`[MM:SS] text`). A JSON sidecar
`transcriptions/<recording_id>.json` SHALL hold segment-level and word-level data (start, end, text) as produced by the engine.
The transcript row SHALL store `md_path` and `json_path`.

#### Scenario: File written
- **WHEN** a transcription completes
- **THEN** the `.md` and `.json` files exist, the DB row stores their paths, and every front-matter field equals the DB value

#### Scenario: A later duplicate fills the device path
- **WHEN** a backfilled recording already has a transcript and a transfer finds the same file on the recorder
- **THEN** the transfer fills `device_path` in the DB and rewrites the transcript's front matter so every field again equals the
  DB value, leaving the body unchanged

### Requirement: Transcription job lifecycle
A `transcribe` job SHALL move through `queued → running → done | failed` (design D8). While a job runs, exactly one `transcripts` row
for that recording SHALL be in status `running`; it ends `done` or `failed`. The recording SHALL record `duration_s` and the
transcript SHALL record `processing_s` and `rtf`. The worker SHALL run `TRANSCRIBE_CONCURRENCY` (default 1) transcriptions at a time and SHALL renew the
job lease every `JOB_HEARTBEAT_S` while the job runs, so a long recording never outlives its lease.

#### Scenario: Decoding failure
- **WHEN** the audio cannot be decoded (corrupt file)
- **THEN** the transcript and job are marked `failed` with `error_code = decode_error`, other jobs keep processing, and the failure appears on the status page

#### Scenario: Raw file unreadable
- **WHEN** the raw audio file is missing or cannot be read when the job runs
- **THEN** the transcript is marked `failed` with `error_code = io_error` and the job is re-queued with backoff up to `JOB_MAX_ATTEMPTS`

#### Scenario: Unexpected engine failure
- **WHEN** the engine raises an error while transcribing that is neither a decode nor a file-system error
- **THEN** the transcript is marked `failed` with `error_code = transcribe_error` and the job is re-queued with backoff up to `JOB_MAX_ATTEMPTS`

#### Scenario: Engine cannot be created
- **WHEN** the worker cannot create the STT engine: the model download fails (`model_download_failed`, retried every 60 s) or `STT_ENGINE` / `STT_MODEL` names nothing pinned (`transcribe_error`, not retried until the worker restarts)
- **THEN** each claimed `transcribe` job is deferred with that `error_code` and its attempt given back, no transcript row is written, the deferral is not counted in `vi.jobs.failed`, and the jobs run once an engine exists

#### Scenario: Worker crash mid-job
- **WHEN** the worker dies while a job is `running` and the lease (`JOB_LEASE_S`) expires without a heartbeat
- **THEN** the reaper marks the stale `running` transcript `failed` with `error_code = lease_expired` and re-queues the job, up to `JOB_MAX_ATTEMPTS`, after which the job is `failed`

#### Scenario: Long job keeps its lease
- **WHEN** a transcription runs longer than `JOB_LEASE_S`
- **THEN** the heartbeat keeps extending `lease_until` and the reaper does not re-queue the job

#### Scenario: Retry
- **WHEN** the user retries a failed transcription from the CLI (`vi transcribe --recording <id>`), the API or the status page
- **THEN** the job is re-queued with `attempts` reset to 0 and `last_error` kept, and the next run increments `attempts` to 1

### Requirement: Successful transcription triggers tagging
When a transcript reaches `done`, the system SHALL queue a `tag` job for it.

#### Scenario: Chain to tagging
- **WHEN** a transcript reaches `done`
- **THEN** a `tag` job is queued for that transcript
