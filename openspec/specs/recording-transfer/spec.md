# recording-transfer Specification

## Purpose
Move new recordings off the handheld recorder, verify and archive them on the device, and keep the original-name mapping in the database and `manifest.csv`. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).

## Requirements
### Requirement: Transfer starts when the recorder is mounted
The system SHALL start a transfer run automatically when the recorder volume (label `IC RECORDER`, config `DEVICE_LABEL`) is mounted
on the host, through the host trigger defined in `platform-runtime`. It SHALL also allow a transfer to be started manually through
the CLI (`vi transfer --device PATH [--trigger auto|cli]`, default `cli`; the host trigger passes `auto`, which is stored in
`transfer_runs.trigger`). In this change the web UI and API SHALL NOT start transfers; the UI shows the CLI command instead.
At most one run per device SHALL execute at a time, enforced by a PostgreSQL advisory lock keyed on `device_id`. Any `transfer_runs`
row still in status `running` for that device when the lock is acquired is stale and SHALL be marked `aborted` with error `stale_run`
before the new run begins.

#### Scenario: Device plugged in
- **WHEN** the recorder is plugged in and mounted at `/run/media/<user>/IC RECORDER`
- **THEN** a transfer run starts within 30 seconds without user action
- **AND** a `transfer_runs` record is created with status `running`

#### Scenario: Manual transfer
- **WHEN** the user runs `vi transfer --device "/run/media/<user>/IC RECORDER"`
- **THEN** a transfer run executes against that path using the same code path as an automatic run

#### Scenario: Transfer already in progress
- **WHEN** a transfer is triggered while another run holds the advisory lock for the same device
- **THEN** the new trigger exits 0 with the message "run in progress", creates no `transfer_runs` row and touches no file

#### Scenario: Stale run from a crash
- **WHEN** a previous run crashed and left a `transfer_runs` row in status `running`
- **THEN** the next run acquires the lock, marks that row `aborted` with error `stale_run`, and proceeds normally

### Requirement: Recursive discovery under REC_FILE
The system SHALL discover audio files (extensions in `DEVICE_AUDIO_EXTENSIONS`, default `mp3,wav`, case-insensitive) in every
directory at any depth under `<device>/REC_FILE/`, except folders on the exclusion list `DEVICE_EXCLUDE_FOLDERS` (default `RADIO01`).
It SHALL NOT scan any other top-level directory, including `ARCHIVE/`, `MUSIC/` and `.Trash-*`. For each file it SHALL record the
device-root-relative path (for example `REC_FILE/ThoughtsAndSuch/261109_1647.mp3`), the source folder name, and `recorded_at`
parsed from a `YYMMDD_HHMM` file name in the timezone `TZ` (null when the name does not match). It SHALL read the vfat volume serial
as `device_id`.

#### Scenario: Files in multiple subfolders
- **WHEN** `REC_FILE/FOLDER01/a.mp3` and `REC_FILE/ThoughtsAndSuch/b.mp3` exist
- **THEN** both are discovered and recorded with their device-root-relative paths and their source folder names

#### Scenario: Excluded folder is skipped
- **WHEN** `REC_FILE/RADIO01/c.mp3` exists and `RADIO01` is on the exclusion list
- **THEN** it is not discovered, copied or archived, and it is not counted in `discovered`

#### Scenario: Excluded folder is absent
- **WHEN** the user has deleted `REC_FILE/RADIO01` from the device
- **THEN** discovery completes with the same results as if the folder were present but excluded, and no warning is logged

#### Scenario: Archive is ignored
- **WHEN** a file exists only under `<device>/ARCHIVE/`
- **THEN** it is not discovered

#### Scenario: Name does not carry a timestamp
- **WHEN** a discovered file is named `memo.mp3`
- **THEN** it is transferred normally with `recorded_at = null`

### Requirement: Content-hash deduplication scoped to successful recordings
The system SHALL identify each recording by the SHA-256 hash of its content. A discovered file whose hash matches a recording in
status `verified` or `archived` SHALL NOT be copied again. A match against a recording in status `failed` or `discovered` is a
retry: the existing row is reused and the copy is attempted again.

#### Scenario: Recording already ingested
- **WHEN** a discovered file's hash matches a recording in status `verified` or `archived`
- **THEN** no copy is made, the transfer item gets `copy_outcome = duplicate`, and the file proceeds to on-device archiving

#### Scenario: Previous attempt failed
- **WHEN** a discovered file's hash matches a recording in status `failed` (for example `verify_mismatch`)
- **THEN** the same recording row is reused, the copy is attempted again, and on success the row becomes `verified`

#### Scenario: Re-plugging the device
- **WHEN** the device is mounted again with no new files
- **THEN** the run completes with status `succeeded`, zero files copied and no errors

### Requirement: Copy with per-file verification
For each new file the system SHALL generate the recording ID (UUIDv7) in the application, insert the `recordings` row with status
`discovered` (hash, size, original name, device path and planned `raw_path`), and only then copy the file into
`raw-data/<recording_id>.<ext>` using a temporary name (`.<recording_id>.tmp`) followed by an atomic rename. It SHALL verify the copy
by re-hashing the destination and comparing hash and size to the source. Only verified files SHALL advance. At the start of every run
the system SHALL delete any leftover `*.tmp` files in `raw-data/`.

#### Scenario: Successful copy
- **WHEN** a new file is copied and the destination hash and size match the source
- **THEN** the recording's status becomes `verified` with `pulled_at`, `verified_at`, `raw_path`, `device_path`, `sha256` and `size_bytes` set, and a `transcribe` job is queued

#### Scenario: Verification mismatch
- **WHEN** the destination hash differs from the source hash
- **THEN** the destination file is removed, the recording is marked `failed` with `error_code = verify_mismatch`
- **AND** the source file on the device is left untouched and is retried on the next run

#### Scenario: Device removed mid-copy
- **WHEN** the device disappears during a copy
- **THEN** the in-flight recording is marked `failed` with `error_code = device_removed`, no temp file remains in `raw-data/`, and the run ends with status `aborted`

#### Scenario: Crash between copy and status update
- **WHEN** the process dies after renaming the file to `raw-data/<recording_id>.mp3` but before the row reaches `verified`
- **THEN** the next run finds the row in `discovered`, re-copies over it and verifies, and no second recording ID is created for that content

#### Scenario: Same original name, different content
- **WHEN** two recordings with different content share the original name `261109_1647.mp3` (for example from different device folders)
- **THEN** each is stored under its own `raw-data/<recording_id>.mp3`, both original names are kept in the database, and nothing is overwritten

### Requirement: Archive on the device, never delete
After a successful verification, the system SHALL move the source file into a **flat** `<device>/ARCHIVE/` folder as
`ARCHIVE/<recording_id>.<ext>`, or `ARCHIVE/<recording_id>__dup<N>.<ext>` (N starting at 1) when that name is taken by an earlier copy
of the same content. The device-root-relative original path SHALL be stored in `recordings.device_path` and `transfer_items.device_path`,
and the archive path in `recordings.archive_path` and `transfer_items.archive_path`. The system SHALL NOT delete any file on the device.

#### Scenario: Successful archive
- **WHEN** a recording is `verified`
- **THEN** the source is renamed to `ARCHIVE/<recording_id>.<ext>`, the filesystem is synced, and the status becomes `archived` with `archived_at` and `archive_path` set
- **AND** the original path (for example `REC_FILE/ThoughtsAndSuch/261109_1647.mp3`) is still recorded in the database

#### Scenario: Duplicate archived against a backfilled recording
- **WHEN** a device file's hash matches a backfilled recording (`device_path` null, `archive_path` null)
- **THEN** the file is moved to `ARCHIVE/<recording_id>.<ext>`, and the recording's `device_path`, `archive_path`, `archived_at` and status `archived` are filled in

#### Scenario: Same content found twice on the device
- **WHEN** a second device file has the same hash as a recording whose `archive_path` is already set
- **THEN** it is moved to `ARCHIVE/<recording_id>__dup1.<ext>`, that path is recorded on its `transfer_items` row only, and nothing is overwritten

#### Scenario: Archive move fails
- **WHEN** the move fails (for example, the device is read-only or was removed)
- **THEN** the recording stays `verified`, `recordings.archive_error` holds the message, the transfer item gets `archive_outcome = archive_failed`, the run ends `partial`, and transcription proceeds anyway

#### Scenario: Archive retried on the next run
- **WHEN** a later run discovers a file whose hash matches a `verified` recording with `archive_error` set
- **THEN** the archive move is attempted again and, on success, `archive_error` is cleared and the status becomes `archived`

### Requirement: Transfer ledger
The system SHALL record every transfer run (`transfer_runs`: device label, `device_id`, trigger `auto|cli`, start and end times,
counts `discovered`, `copied`, `duplicates`, `failed`, `archived`, `archive_failed`, final status `succeeded|partial|failed|aborted`,
and `trace_id`) and every per-file outcome (`transfer_items`: device path, `copy_outcome`, `archive_outcome`, archive path,
error code and message). `transfer_items.recording_id` is null when the file failed before it could be hashed.

#### Scenario: Run summary
- **WHEN** a run discovers 5 files, copies 3 new ones, archives all 5 and fails to archive none
- **THEN** its `transfer_runs` row shows `discovered=5, copied=3, duplicates=2, failed=0, archived=5, archive_failed=0`, status `succeeded`, and a non-null `trace_id`

#### Scenario: Per-file outcome
- **WHEN** a file is copied and then archived
- **THEN** its `transfer_items` row shows `copy_outcome = copied` and `archive_outcome = archived`

#### Scenario: File unreadable before hashing
- **WHEN** reading a file fails before its hash is known
- **THEN** a `transfer_items` row with `recording_id` null, the device path and `copy_outcome = failed` is written

### Requirement: Original-name manifest
After every transfer run and every backfill the system SHALL rewrite `raw-data/manifest.csv` with one line per recording
(recording ID, sha256, original name, device path, archive path, recorded_at, origin), so the mapping survives the loss of the
database. The CLI SHALL print or export the same mapping with `vi archive-map [--csv]`.

#### Scenario: Manifest after a run
- **WHEN** a transfer run ends (in any status)
- **THEN** `raw-data/manifest.csv` contains every recording in the database, including the ones from this run

### Requirement: Backfill existing raw data
The system SHALL provide a one-time import (`vi backfill <dir>`) that registers existing audio files and the existing transcript
without touching any device. Backfilled files SHALL be renamed in place to `raw-data/<recording_id>.<ext>` with the original name
recorded, so that every file in `raw-data/` follows the same naming. An existing transcript named after an original file SHALL be
imported as transcript version 1 (`engine = faster-whisper`, `model_name = small.en`, `model_version` null, status `superseded`)
and moved to `transcriptions/_superseded/<recording_id>.v1.md`. This import is the only superseded transcript in this change.

#### Scenario: Backfill existing files
- **WHEN** the backfill runs against `raw-data/` containing 11 mp3s
- **THEN** 11 recordings are created with status `verified`, `device_path` null, `archive_path` null and `origin = backfill`
- **AND** each file is renamed to `raw-data/<recording_id>.mp3`, its original name is stored in `recordings.original_name`, and a `transcribe` job is queued for each

#### Scenario: Backfill existing transcript
- **WHEN** `transcriptions/261109_1647.md` exists for a backfilled file originally named `261109_1647.mp3`
- **THEN** it is stored as transcript version 1 with status `superseded` at `transcriptions/_superseded/<recording_id>.v1.md`, and the Parakeet run later writes version 2 as `transcriptions/<recording_id>.md`

#### Scenario: Backfill is idempotent
- **WHEN** the backfill is run a second time on the same directory
- **THEN** no new recordings are created and no file is renamed

