# transcription Specification

## Purpose
Transcribe each verified recording locally on the CPU with Parakeet, and write the transcript to the database and to `transcriptions/`. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).
## Requirements
### Requirement: Local transcription of verified recordings
The system SHALL transcribe each recording whose status is `verified` or `archived` and which has no transcript in status `done`.
Transcription is normally driven by the `transcribe` job queued when a recording becomes `verified`; `vi transcribe --pending`
SHALL additionally sweep for eligible recordings that have no `transcribe` job at all; recordings whose job failed are retried
explicitly (`vi transcribe --recording <id>`, the API or the status page), and the sweep reports how many it skipped (round 8 Q3).
A recording whose `done` transcript is **current** (its `model_name` and `model_version` equal the configured model's) SHALL NOT be
transcribed again; one whose `done` transcript is **outdated** MAY be re-transcribed as the requirement "Re-transcription after a
model switch" describes. Speech-to-text SHALL run entirely inside the worker container on the local machine (CPU). Audio SHALL NOT
be sent to any external service.

#### Scenario: New recording transcribed
- **WHEN** a recording becomes `verified`
- **THEN** a `transcribe` job is queued and, once processed, a transcript with status `done` exists for it

#### Scenario: No network for STT
- **WHEN** the worker runs with outbound network disabled
- **THEN** transcription still succeeds

#### Scenario: Sweep finds a missed recording
- **WHEN** a `verified` recording has no transcript and no `transcribe` job (for example after a manual DB fix)
- **THEN** `vi transcribe --pending` queues a job for it

#### Scenario: Sweep leaves failed recordings alone
- **WHEN** a `verified` recording's latest `transcribe` job is `failed`
- **THEN** `vi transcribe --pending` queues nothing for it and reports it as skipped

#### Scenario: Sweep ignores outdated transcripts
- **WHEN** a recording's only `done` transcript was made by `nvidia/parakeet-tdt-0.6b-v3` and the configured model is `fluid-speech-pro`
- **THEN** `vi transcribe --pending` queues nothing for it (re-transcription is `vi transcribe --outdated`)

#### Scenario: Already transcribed
- **WHEN** the user runs `vi transcribe --recording <id>` for a recording whose `done` transcript is current
- **THEN** the command exits 2 with "already transcribed with the configured model" and no job is queued

#### Scenario: Duplicate job for a current transcript
- **WHEN** the worker claims a `transcribe` job for a recording whose `done` transcript became current after the job was queued
- **THEN** the job completes with no work, no transcript row is written and no file changes

### Requirement: Configurable engine with a Parakeet default
The system SHALL run speech-to-text behind an `SttEngine` interface, selected through configuration (`STT_ENGINE`: `parakeet`, or
`fake` for throwaway stacks; `STT_MODEL`). The model SHALL be **`fluid-speech-pro`** (`STT_MODEL = FluidVoice-Labs/fluid-speech-pro-onnx`,
FluidVoice-Labs' ONNX build of a Parakeet-TDT 0.6B v3 fine-tune, fp32, CC-BY-4.0), shipped in the worker image (requirement "Model
shipped in the worker image") and run via sherpa-onnx on CPU with `STT_THREADS` threads and the same recognizer settings as before;
it is the only accepted `STT_MODEL`. A model change ships as a new worker image and applies to recordings transcribed after it, and
to existing recordings only when they are re-transcribed. Audio longer than `STT_CHUNK_MAX_S` (default 30 s) SHALL be split on
silence (VAD) and stitched back with timestamps relative to the start of the whole recording. Each segment's `words` SHALL hold one
entry per spoken word, with that word's start and end. `engine`, `model_name` and `model_version` SHALL be stored on every
transcript, and `language` when the engine reports one (sherpa-onnx reports none for this model, so it is null; round 8 Q1).

#### Scenario: Default model
- **WHEN** no model is configured
- **THEN** `fluid-speech-pro` is used, and the transcript records `engine = parakeet`, `model_name = FluidVoice-Labs/fluid-speech-pro-onnx` and `model_version = rev:fa588e9f87f1b9ad`

#### Scenario: Other model refused
- **WHEN** `STT_MODEL = nvidia/parakeet-tdt-0.6b-v3` (no longer shipped) is configured
- **THEN** the worker reports `stt_state = config_error`, defers each claimed `transcribe` job with `transcribe_error` and writes no transcript, as for any model it does not have

#### Scenario: Upgrade with the old model in .env
- **WHEN** an existing install's `.env` still sets `STT_MODEL = nvidia/parakeet-tdt-0.6b-v3` and the stack restarts on the new worker image
- **THEN** `GET /api/health` shows `stt_state = config_error`, the status page shows the cannot-transcribe banner, no transcript is written, and `.env.example` names `FluidVoice-Labs/fluid-speech-pro-onnx`

#### Scenario: Long recording
- **WHEN** a 15-minute recording is transcribed
- **THEN** the audio is segmented on silence, every segment is transcribed, and segment timestamps are relative to the start of the whole recording

#### Scenario: Word timestamps
- **WHEN** a segment "turn on the lights" is transcribed
- **THEN** its `words` holds four entries, "turn", "on", "the", "lights", in order, each with a start no earlier than the previous word's, and their joined text equals the segment text

#### Scenario: Engine switched
- **WHEN** the worker is rebuilt with a new model and restarted
- **THEN** recordings transcribed afterwards record the new model, and existing `done` transcripts are untouched until `vi transcribe --outdated` or `--recording` queues them

### Requirement: Markdown transcript output
The system SHALL write each current transcript to `transcriptions/<recording_id>.md`, matching the raw-data file name, with YAML
front matter (`recording_id`, `original_name`, `device_path`, `recorded_at`, `duration_s`, `engine`, `model` (= `model_name`),
`model_version`, `language`, `created_at`). The body SHALL contain timestamped segments (`[MM:SS] text`). A JSON sidecar
`transcriptions/<recording_id>.json` SHALL hold segment-level and word-level data (start, end, text) as produced by the engine.
The transcript row SHALL store `md_path` and `json_path`. A transcript replaced by re-transcription SHALL keep its files under
`transcriptions/_superseded/<recording_id>.v<version>.md` and `.json`, and its row SHALL store those paths. A `superseded` row SHALL
record why in `supersede_reason`, written by the system and holding no transcript text; every other row SHALL have none (a database
CHECK). The reason is not shown in the API or the UI.

#### Scenario: File written
- **WHEN** a transcription completes
- **THEN** the `.md` and `.json` files exist, the DB row stores their paths, and every front-matter field equals the DB value

#### Scenario: A later duplicate fills the device path
- **WHEN** a backfilled recording already has a transcript and a transfer finds the same file on the recorder
- **THEN** the transfer fills `device_path` in the DB and rewrites the transcript's front matter so every field again equals the
  DB value, leaving the body unchanged

#### Scenario: Replaced transcript keeps its files
- **WHEN** recording R's version 2 transcript (int8) is replaced by version 3 (Fluid)
- **THEN** `transcriptions/_superseded/R.v2.md` and `R.v2.json` hold the version 2 text and words unchanged, the version 2 row stores those paths with status `superseded`, and `transcriptions/R.md` holds version 3 with `model: FluidVoice-Labs/fluid-speech-pro-onnx`

#### Scenario: Supersede reason recorded
- **WHEN** recording R's version 2 (int8) is replaced by version 3 (Fluid)
- **THEN** version 2's `supersede_reason` is `model switch: nvidia/parakeet-tdt-0.6b-v3 sha256:1495e91b59d7fc53 -> FluidVoice-Labs/fluid-speech-pro-onnx rev:fa588e9f87f1b9ad`, and version 3's is null

#### Scenario: Existing backfill rows get a reason
- **WHEN** migration 0007 runs on a database holding a backfilled `small.en` row in status `superseded`
- **THEN** that row's `supersede_reason` is `imported by backfill: faster-whisper small.en`, and the downgrade removes the column and the CHECK without touching any other column

#### Scenario: Reason without a superseded status refused
- **WHEN** a row with status `done` is written with a `supersede_reason`, or a row is set `superseded` without one
- **THEN** the database refuses it (`ck_transcripts_supersede_reason`)

#### Scenario: Backfill import untouched
- **WHEN** a recording has the backfilled `small.en` version 1 at `_superseded/R.v1.md` and its version 2 is replaced
- **THEN** `R.v1.md` is unchanged and the new copy is `R.v2.md`; no file is overwritten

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
- **WHEN** the worker cannot create the STT engine: the model folder in the image is missing, incomplete or for another commit (`model_missing`, retried every 60 s) or `STT_ENGINE` / `STT_MODEL` names a model the image does not ship (`transcribe_error`, not retried until the worker restarts)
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

### Requirement: Re-transcription after a model switch
The system SHALL let the user re-transcribe recordings whose `done` transcript is outdated, from the CLI only:
`vi transcribe --outdated` SHALL queue a `transcribe` job for every `verified` or `archived` recording that is not discarded, whose
`done` transcript is outdated and that has no queued or running `transcribe` job, and SHALL print how many it queued and how many it
skipped as discarded or already queued. `vi transcribe --recording ID` SHALL queue one such recording. Exactly one of `--pending`,
`--recording` and `--outdated` SHALL be given, else exit 2. The worker SHALL write the new transcript as the next `version`,
`running` beside the outdated `done` one; a job for a recording that is discarded by the time it is claimed and already has a
`done` transcript SHALL complete with no work. On success the worker SHALL, in one transaction, set the outdated row `superseded` with its
`_superseded` paths and its `supersede_reason`, set the new row `done` and queue a `tag` job. A `_superseded` copy SHALL be written through a temporary name and SHALL NOT
overwrite an existing copy, and the new files SHALL replace `<id>.md` and `.json` by rename. A reader of transcript files SHALL
lock the recording row for share first, so it never sees a switch half done. If the job fails, the outdated transcript SHALL stay `done` and
its files SHALL be where they were. The `transcribe.job` span SHALL carry `vi.transcript.replaced_version` when the job supersedes
a transcript, and no transcript text.

#### Scenario: Outdated sweep
- **WHEN** three non-discarded recordings have `done` int8 transcripts, one discarded recording has one too, and the configured model is `fluid-speech-pro`
- **THEN** `vi transcribe --outdated` queues three jobs, prints `queued 3 recording(s)` and reports one skipped as discarded

#### Scenario: Sweep is safe to repeat
- **WHEN** `vi transcribe --outdated` runs twice before the worker claims anything
- **THEN** the second run queues nothing and reports three already queued

#### Scenario: Nothing outdated
- **WHEN** every `done` transcript is current
- **THEN** `vi transcribe --outdated` prints `queued 0 recording(s)` and exits 0

#### Scenario: Flags conflict
- **WHEN** the user runs `vi transcribe --outdated --pending`
- **THEN** the command exits 2 and queues nothing

#### Scenario: Discarded recording refused
- **WHEN** the user runs `vi transcribe --recording ID` for a discarded recording with an outdated transcript
- **THEN** the command exits 2 with "discarded" and no job is queued

#### Scenario: Successful switch
- **WHEN** the worker re-transcribes recording R whose version 2 is `done` (int8)
- **THEN** version 3 is `done` with `model_name = FluidVoice-Labs/fluid-speech-pro-onnx`, version 2 is `superseded`, exactly one `done` transcript exists for R, a `tag` job is queued for version 3, and the span has `vi.transcript.replaced_version = 2`

#### Scenario: Re-transcription fails to decode
- **WHEN** re-transcribing R raises a decode error
- **THEN** version 3 is `failed` with `decode_error`, version 2 stays `done` with `md_path = transcriptions/R.md`, `R.md` is byte-for-byte unchanged, nothing is written under `_superseded/`, and R shows stage `failed` with Retry

#### Scenario: Commit fails after the files are written
- **WHEN** the database commit of the switch raises after the new files and the `_superseded` copies are written
- **THEN** `transcriptions/R.md` and `R.json` are restored to version 2's bytes, the `_superseded` copies and the new files are removed, and version 2 is still `done`

#### Scenario: Worker reaped mid-switch
- **WHEN** the job's lease expires and another worker reclaims it before the first one commits
- **THEN** the first worker writes no files and no rows (stale claim), and the reclaimed run produces exactly one new `done` version

#### Scenario: Crash after the new files, before the commit
- **WHEN** the worker is killed after renaming the version 3 files over `R.md` and `R.json` and before its commit, and the job is retried
- **THEN** `_superseded/R.v2.md` still holds version 2's bytes (the retry keeps the existing copy), the retry commits version 3 `done` and version 2 `superseded` with those paths, and version 2's text is not lost

#### Scenario: Existing copy names another model
- **WHEN** `_superseded/R.v2.md` already exists and its front matter does not name version 2's `model` and `model_version`
- **THEN** the job fails with `transcribe_error`, the copy and `R.md` are untouched, and version 2 stays `done`

#### Scenario: Reader during a switch
- **WHEN** the review item for R's version 2 suggestion is requested while the switch holds R's row
- **THEN** the request waits for the commit (or rollback) and returns version 2's excerpt, read from the committed path

#### Scenario: Recording discarded while queued
- **WHEN** recording R is discarded after its re-transcription job is queued and before it is claimed
- **THEN** the job completes with no work, R's outdated transcript stays `done`, and no file changes (a first transcription of a discarded recording is unchanged: it still runs)

#### Scenario: Transfer fills the device path during a switch
- **WHEN** a transfer sets R's `device_path` while R is being re-transcribed
- **THEN** the new `R.md` front matter carries the new `device_path` and the `_superseded` copy keeps the old front matter

#### Scenario: Telemetry carries no text
- **WHEN** a re-transcription runs with an in-memory span exporter
- **THEN** `transcribe.job` has `stt.model` and `vi.transcript.replaced_version` and no attribute or event holds transcript text

#### Scenario: A later model switch
- **WHEN** a later worker image ships another model after every recording was re-transcribed with Fluid
- **THEN** `vi transcribe --outdated` queues every recording again, and the worker writes version 4, keeping versions 2 and 3 as `superseded` with their files and reasons

### Requirement: Model shipped in the worker image
The worker image SHALL contain the model files at build time: the image build SHALL fetch the recognizer files of
`FluidVoice-Labs/fluid-speech-pro-onnx` at the pinned commit `fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581` and the pinned Silero VAD file,
SHALL check each file's size and sha256 against the pin list committed in the repository, and SHALL fail on any difference. The
worker SHALL NOT download a model at runtime. A worker whose model folder is missing, incomplete or for another commit SHALL defer
`transcribe` jobs with `model_missing` and write no transcript. Only the worker image SHALL carry the model; the `api`, `migrate` and
`cli` images SHALL NOT.

#### Scenario: Build with the pinned files
- **WHEN** the worker image is built and Hugging Face serves the pinned files
- **THEN** `/opt/models/fluid-speech-pro/` in the image holds every pinned file and a marker naming the commit, and the worker transcribes with no network

#### Scenario: Changed file refused at build
- **WHEN** one file's bytes differ from its pinned sha256
- **THEN** the build fails naming the file, and no image is tagged

#### Scenario: Short file refused at build
- **WHEN** a file is served shorter than its pinned size
- **THEN** the build fails before hashing it

#### Scenario: Unsafe name in the pin list
- **WHEN** the pin list names a file that is absolute or contains `..` or a path separator
- **THEN** the fetch script refuses it before any request

#### Scenario: Model folder missing
- **WHEN** the worker starts from an image or a mount where `/opt/models/fluid-speech-pro/` lacks `encoder-model.onnx.data`
- **THEN** each claimed `transcribe` job is deferred with `model_missing`, no transcript row is written, and the deferral is not counted in `vi.jobs.failed`

#### Scenario: Marker for another commit
- **WHEN** the folder's marker names a different commit than the code's pin
- **THEN** the worker treats the model as missing (`model_missing`)

#### Scenario: Small images stay small
- **WHEN** the `vi-py` image used by `api`, `migrate` and `cli` is built
- **THEN** it contains no file under `/opt/models/`

#### Scenario: Offline from the first start
- **WHEN** the worker starts for the first time with outbound network disabled
- **THEN** transcription succeeds

