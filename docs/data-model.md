# Data model

Status: implemented (M1, M2, M3, M4)

Milestone 1 parts (platform, database, observability, transfer, status API/UI) are implemented; gate M1 passed 2026-11-16 (UAT in `questions/uat-m1.md`). Milestone 2 parts (transcription tables and error codes) are implemented; gate M2 passed 2026-11-19 (UAT in `questions/uat-m2.md`). Milestone 3 parts (migrations `0005` and `0006`, the tagging and review tables as written by the worker and the API, the tagging error codes) are implemented; gate M3 passed 2026-11-21 (UAT in `questions/uat-m3.md`). Change `adopt-fluid-speech-pro` (ADR-0022) adds migrations `0007` and `0008`: `transcripts.supersede_reason` and the `worker_status` table; applied to the live database in its M2 (2026-12-15).

Source change: `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope` (design D7, D18). Code: `src/voiceintake/db/models.py` (tables), `enums.py` (enum and error-code values; columns hold the plain strings, and the database CHECKs on them are `ck_reviews_method` and `ck_transcripts_supersede_reason`), `views.py` (`v_recording_status`), `queue.py`, migrations in `src/voiceintake/db/migrations/versions/`. Requirements: `openspec/specs/`.

## Entity-relationship diagram

```mermaid
erDiagram
  transfer_runs ||--o{ transfer_items : contains
  recordings ||--o{ transfer_items : "seen in"
  recordings ||--o{ transcripts : has
  transcripts ||--o{ tag_suggestions : receives
  classifier_versions ||--o{ tag_suggestions : produced
  categories ||--o{ tag_suggestions : "best_existing"
  tag_suggestions ||--o| reviews : "decided by"
  categories ||--o{ reviews : "final category"
  categories ||--|{ category_versions : "history"
  categories ||--o{ recordings : "assigned (current)"
  reviews ||--o| recordings : "assigned_review_id"
  jobs }o--|| recordings : "targets"

  transfer_runs {
    uuid id PK
    text device_label
    text device_id "vfat serial, or label if unreadable"
    text trigger "auto|cli"
    text status "running|succeeded|partial|failed|aborted"
    int discovered
    int copied
    int duplicates
    int failed
    int archived
    int archive_failed
    timestamptz started_at
    timestamptz ended_at
    text error_code "stale_run|device_removed|db_error|io_error, nullable"
    text trace_id
  }
  transfer_items {
    uuid id PK
    uuid run_id FK
    uuid recording_id FK "nullable: failed before hashing"
    text device_path "device-root-relative, e.g. REC_FILE/ThoughtsAndSuch/261109_1647.mp3"
    text archive_path "ARCHIVE/{recording_id}[__dupN].ext, nullable"
    text copy_outcome "copied|duplicate|retried|failed"
    text archive_outcome "archived|archive_failed|not_attempted"
    text error_code
    text error_message
  }
  recordings {
    uuid id PK "UUIDv7 generated in Python before the copy"
    char64 sha256 UK
    bigint size_bytes
    text original_name "e.g. 261109_1647.mp3"
    text source_folder "e.g. ThoughtsAndSuch, null if backfill"
    text device_path "device-root-relative, null if backfill and never seen on device"
    text raw_path "raw-data/{id}.ext"
    timestamptz recorded_at "parsed YYMMDD_HHMM in TZ, null if no match"
    float duration_s "filled by the transcribe job from the decoded audio"
    text origin "device|backfill"
    text status "discovered|verified|archived|failed"
    timestamptz pulled_at
    timestamptz verified_at
    timestamptz archived_at
    text archive_path "ARCHIVE/{id}.ext on device, nullable"
    text archive_error "nullable; set while archive is pending"
    text error_code "verify_mismatch|device_removed|io_error, nullable; cleared on a successful retry"
    uuid category_id FK "current assignment, nullable"
    int category_version "nullable"
    uuid assigned_review_id FK "nullable"
    timestamptz assigned_at
    timestamptz discarded_at "nullable; set by the Discard action"
    text trace_id
  }
  transcripts {
    uuid id PK
    uuid recording_id FK
    int version "1, or 1=import + 2=first run for backfilled files"
    text status "running|done|failed|superseded"
    text engine "parakeet (faster-whisper only for the imported v1)"
    text model_name "FluidVoice-Labs/fluid-speech-pro-onnx since ADR-0022"
    text model_version "rev:first 16 hex of the pinned commit, or a file checksum before ADR-0022"
    text md_path
    text json_path
    text language "null for Parakeet: sherpa-onnx does not report it (round 8 Q1)"
    float processing_s
    float rtf
    text error_code
    text trace_id
    text supersede_reason "set if and only if status is superseded (migration 0007); never transcript text"
    timestamptz created_at
  }
  worker_status {
    text id PK "always worker: one row, upserted (migration 0008)"
    timestamptz started_at
    timestamptz last_seen_at
    text stt_model_name "nullable"
    text stt_model_version "nullable"
    text stt_state "starting|ready|model_missing|config_error"
  }
  categories {
    uuid id PK
    text name UK "editable, case-insensitive unique"
    text kind "journal|article|project"
    text description
    text origin "seed | suggested (accepted classifier proposal) | human (Categories page)"
    bool active
    int version "starts 1, +1 per edit"
    timestamptz created_at
    timestamptz updated_at
  }
  category_versions {
    uuid id PK
    uuid category_id FK
    int version "UK with category_id"
    text name
    text kind
    text description
    bool active
    text change_note "nullable"
    text edited_by
    timestamptz edited_at
  }
  classifier_versions {
    uuid id PK
    char64 fingerprint UK
    text provider
    text model
    text prompt_template
    int n_chars
    int schema_version
    jsonb category_snapshot
    timestamptz created_at
  }
  tag_suggestions {
    uuid id PK
    uuid transcript_id FK
    uuid classifier_version_id FK
    uuid best_category_id FK "nullable: proposal-only suggestion"
    int best_category_version
    float confidence "nullable"
    jsonb alternatives "nullable"
    jsonb proposed_category "nullable"
    text rationale "nullable"
    text bucket "high|low|new"
    text status "pending|reviewed|superseded"
    int input_tokens "nullable"
    int output_tokens "nullable"
    int repair_attempts "0..TAG_MAX_REPAIRS"
    jsonb validation_log "errors per attempt"
    char64 input_sha256 "nullable, null only before migration 0005; sha256 of the rendered messages of the first model call, text-free"
    text trace_id
    timestamptz created_at
  }
  reviews {
    uuid id PK
    uuid suggestion_id FK "unique"
    text action "accept|change|accept_new|reject_new|discard"
    uuid final_category_id FK "null for discard"
    int final_category_version "null for discard"
    text reviewer "REVIEWER_NAME, default local"
    text method "single|bulk, default single, bulk accept writes bulk"
    bool transcript_issue "default false, reviewer flagged the transcript"
    text note "nullable, database only, never in logs, spans or metrics"
    timestamptz reviewed_at
    timestamptz undone_at "nullable, set on a discard review when the recording is un-discarded (migration 0006)"
  }
  jobs {
    bigint id PK
    text kind "transcribe|tag"
    uuid recording_id FK
    uuid transcript_id "set for tag jobs"
    text status "queued|running|done|failed"
    int attempts
    uuid claim_token "nullable; replaced on every claim to fence obsolete workers"
    int max_attempts "JOB_MAX_ATTEMPTS"
    timestamptz run_after
    timestamptz lease_until "extended by heartbeat"
    text error_code "nullable"
    text last_error
    text trace_id
    timestamptz created_at
  }
```

## Constraints, IDs, dedup, assignment, manifest

- Constraints: `UNIQUE(recordings.sha256)`, `UNIQUE(reviews.suggestion_id)`, `UNIQUE(category_versions.category_id, version)`,
  `UNIQUE(lower(categories.name))`, `CHECK (lower(name) NOT IN reserved list)`, partial unique indexes so that at most one `done` and at
  most one `running` transcript exist per recording, `CHECK ((category_id IS NULL) = (category_version IS NULL))` on `recordings`,
  `CHECK (recording_id IS NOT NULL OR copy_outcome = 'failed')` on `transfer_items`, and `CHECK (method IN ('single', 'bulk'))` on `reviews` (`ck_reviews_method`, migration `0005`) and `CHECK ((status = 'superseded') = (supersede_reason IS NOT NULL))` on `transcripts` (`ck_transcripts_supersede_reason`, migration `0007`). The name check and unique index on categories are `ck_categories_reserved_name` and `uq_categories_lower_name` (a unique index on `lower(name)`).
- **Deferred foreign key:** `recordings.assigned_review_id` references `reviews.id`, but `reviews` references `tag_suggestions`, which references `transcripts`, which references `recordings`. The migration therefore creates `recordings` without the constraint and adds `fk_recordings_assigned_review` after `reviews` exists (`use_alter`); the downgrade drops it first.
- **Nullability choices:** `tag_suggestions.best_category_id`, `best_category_version`, `confidence`, `alternatives`, `rationale`, `input_tokens` and `output_tokens` are nullable because a suggestion may be a pure new-category proposal (bucket `new`) and token counts may be unavailable from a provider. `recordings.category_id` and `category_version` are nullable together (`ck_recordings_assignment`). `transcripts` columns other than `recording_id`, `version`, `status` and `created_at` are nullable so a `running` or `failed` row can exist before output does. `jobs.transcript_id` is set only for `tag` jobs. Migration `0005` added `tag_suggestions.input_sha256` and `reviews.note` as nullable (rows written before it keep a null hash and note) and `reviews.method` (default `single`) and `reviews.transcript_issue` (default false) as not null with server defaults, so an existing review reads back `single`, false, null. Migration `0006` added `reviews.undone_at` (nullable): un-discard sets it on the recording's latest discard review, so that review no longer reads as the standing decision; rows from before the migration keep it null except the backfill below.
- **Extra indexes** (beyond the unique ones above): `ix_transfer_items_run_id`, `ix_transfer_items_recording_id`, `ix_transcripts_recording_id`, `ix_tag_suggestions_transcript_id`, `ix_jobs_claim` on `(kind, status, run_after)` for the queue claim, `ix_jobs_recording`; the partial unique indexes are `uq_transcripts_done`, `uq_transcripts_running` and `uq_jobs_active` (`jobs (recording_id, kind) WHERE status IN ('queued','running')`, migration `0003`; `enqueue` uses `INSERT ... ON CONFLICT DO NOTHING` against it, so two sessions cannot create two active jobs). `claim` increments `jobs.attempts` and replaces the nullable `jobs.claim_token` UUID on every claim. The transcription heartbeat and worker state transitions validate both values, so a retry cannot make an obsolete worker's attempt number valid again. `reap_expired` requeues an expired lease while `attempts < max_attempts` and otherwise marks the job `failed` with `lease_expired`; an exhausted `tag` job whose transcript a re-transcription has replaced is re-pointed at the current `done` transcript and queued with `attempts = 0` instead (design row 30). The tag worker locks the recording (`FOR SHARE`) before its job row, the order of every writer that holds the recording and then queues a tag job.
- **IDs:** UUIDv7. `recordings.id` is generated in Python (`uuid.uuid7()`, new in 3.14) because the file is named before the row is
  committed; every other table uses PostgreSQL 18's built-in `uuidv7()` as its default. They are time-ordered, so ID-named files sort by ingestion time.
- **Dedup rule:** a discovered file whose hash matches a recording in `verified` or `archived` is a duplicate (no copy, archive only).
  A match against `failed` or a stale `discovered` row is a retry that reuses the row. This keeps `UNIQUE(sha256)` and "retry after
  `verify_mismatch`" compatible.
- **Assignment:** `recordings.category_id` / `category_version` / `assigned_review_id` is the one place the current category of a
  note lives. Reviews write it; nothing else does. `discarded_at` is set by the Discard action and cleared by un-discard.
- **Manifest:** after every transfer run and backfill the CLI rewrites `raw-data/manifest.csv` (id, sha256, original_name,
  device_path, archive_path, recorded_at, origin). It is the off-database copy of the name mapping.
- **File naming by recording ID:** one name everywhere avoids ambiguity between recordings that share an original name.

  | Location | Name |
  | --- | --- |
  | `raw-data/` | `<recording_id>.<ext>` |
  | Device `ARCHIVE/` | `<recording_id>.<ext>` (`__dup<N>` only for repeat copies of the same content) |
  | `transcriptions/` | `<recording_id>.md` and `<recording_id>.json` (current version) |
  | `transcriptions/_superseded/` | `<recording_id>.v<N>.md` / `.json`, kept for every replaced transcript (the backfill's import and each re-transcription); a copy that exists is never overwritten |

  The original file name and device path live in `recordings.original_name` / `device_path` and in the transcript front matter. A transfer that fills `device_path` on an already transcribed (backfilled) recording rewrites that line of the front matter, so the two stay equal.
- **Current and outdated transcripts (ADR-0022):** a recording's current transcript is its one `done` row (`uq_transcripts_done`); its `md_path` and `json_path` point at `transcriptions/<id>.md` and `.json`, and there is no separate "current path" column. The configured model identity is `(model_name, model_version)` of the baked model (the fake engine's own identity under `STT_ENGINE=fake`), computed without loading the model. A `done` transcript with that identity is **current**; any other `done` transcript is **outdated** and `vi transcribe --outdated` replaces it. The worker's `_finish` does the switch in one transaction under the job and recording locks: it locks the outdated row, copies its files to `_superseded/<id>.v<old version>.md` and `.json` (through a temporary name, never over an existing copy, which must name the old row's model), sets the old row `superseded` with the `_superseded` paths and `supersede_reason = 'model switch: <old name> <old version> -> <new name> <new version>'`, sets the new row `done`, completes the job, queues the `tag` job and flushes all of it, then writes the new files over `<id>.md` and `.json` (temporary name and rename) and commits. A failed flush rolls the transaction back and releases the locks at once, so every write reaches the database before a new file is published and only the COMMIT follows the files. On an exception after the new files are published the originals are put back before the rollback releases the recording lock; before that the live files are still the originals, and only this attempt's `_superseded/` copies are removed. If the COMMIT itself raises, the server may have committed anyway: a fresh session takes `FOR SHARE` on the recording (it waits for the failed transaction to end), reads the new row's status and leaves the files when the switch is recorded, puts them back when it is not, and keeps both versions and logs an error when the database cannot be read. A hard crash in that window leaves `<id>.md` with the new text while the database still points at the old version; the runbook says how to spot and finish it. Readers of the files take `FOR SHARE` on the recording row first, so they never see a switch half done. `supersede_reason` is code-written text (the backfill writes `imported by backfill: faster-whisper small.en`, which migration `0007` also fills into the existing `superseded` rows) and is not exposed in the API or the UI.
- **Worker status (ADR-0022):** `worker_status` has one row, `id = 'worker'`, upserted by the worker (`worker/status.py`): at start (`starting`), when the engine is created (`ready`, or `model_missing`, or `config_error`), every 5 minutes (`WORKER_STATUS_INTERVAL_S` = 300, checked on the worker's 5 s tick) and at once on a state change. A failed write is logged and retried on the next tick; it never stops the worker. `GET /api/health` derives `worker.state` from `last_seen_at`: `ok` within `WORKER_STALE_AFTER_S` = 660 s, else `stale`; no row is `never_seen`. Both constants are in code. The row holds no transcript text and no paths.
- **Category edits:** one transaction. With `expected_version`, update `categories` (`version = version + 1`) and insert a `category_versions` row. A version mismatch returns 409. The seed migration inserts version 1 plus its history row for each category. Categories have no slug. The category service (`voiceintake.tagging.categories`) does this under `SELECT ... FOR UPDATE` on the category row and never commits: the caller owns the transaction. A save that changes no field (after stripping) bumps nothing and adds no history row; activate and deactivate are edits like any other. A pending suggestion is flagged "category edited" when its `best_category_id` is set and its `best_category_version` is lower than that category's current `version`; the flag is derived on read, never stored.
- **Optimistic concurrency for review (M3):** a decision POST carries `expected_status`. A mismatch, or a suggestion that is no longer `pending`, returns 409 `stale_status`. Each decision is one transaction that locks the recording (`FOR UPDATE`), then the suggestion, then the final category, so two tabs cannot both win and the review stores the category's version at the moment it commits (`api/routers/review.py`). The suggestion is read without a lock first, only to find its recording, and read again under its lock, where `expected_status` is checked. The recording comes before the suggestion because the tag worker's store does the same (a share lock on the recording, then the update of the transcript's pending suggestion); the opposite order let a re-tag that finished during a decision deadlock. Bulk accept locks their recordings, then their suggestions, then their categories, each in primary-key order, and is all or none.
- **Suggestion lifecycle (M3):** the worker inserts a `pending` suggestion and, in the same transaction, marks every earlier `pending` suggestion of the same recording, across all its transcripts, `superseded` (a `reviewed` one stays `reviewed`), so a re-transcribed note is in the review queue once. After its share lock on the recording the worker re-reads its transcript and stores nothing when it is no longer `done` (it was replaced while the model ran); it then completes its job and queues one for the recording's current `done` transcript. The switch re-points a still `queued` `tag` job of the recording to the new transcript. A review marks its suggestion `reviewed`. Nothing deletes suggestions. A `tag` job for a discarded recording ends `done` with nothing stored, also when the discard commits while the model runs.
- **Classifier versions (M3):** `classifier_versions` rows are created by `INSERT ... ON CONFLICT (fingerprint) DO NOTHING` when the worker stores a suggestion (never from inside the graph) and are never changed. The fingerprint is a sha256 over provider, model, the sha256 of the prompt template, `n_chars`, the schema version and the sorted `(category_id, category_version)` pairs; names and descriptions are not hashed because an edit bumps the version. `category_snapshot` is a list of `{key, category_id, version, name, kind, description}` in key order (`C1`…`Cn`, categories ordered by UUID, so by creation), which is what lets an evaluation rebuild the prompt.
- **JSON columns of `tag_suggestions` (M3):** `alternatives` is `[{category_id, category_version, confidence}]`; `proposed_category` is `{name, kind, description, rationale}`, or SQL null when there is no proposal; `validation_log` is `[{attempt, errors: [{code, message, options}]}]`, one entry per invalid attempt (an empty list when the first answer was valid). Messages never quote the transcript. For a job that failed with `invalid_output` the same log is the JSON in `jobs.last_error`.
- **Classifier input hash (M3):** `tag_suggestions.input_sha256` is the sha256 of the first model call's messages (system and user, as role and content pairs), not of a repair call. It holds no text. `voiceintake.tagging.prompt.render_messages` builds those messages from the stored classifier version (template, `n_chars`, snapshot), the recording's `source_folder` and the transcript text, so a test, and later an evaluation, can rebuild the hash from stored rows and the transcript file. See ADR-0015.
- **Review signals (M3):** every review carries `method` (`bulk` only for a bulk accept), `transcript_issue` and `note`. The API trims a note, stores a blank one as null and rejects more than 500 characters (422 `validation_error`, field `note`). The note lives in this column and is returned by the decision and recording-detail endpoints; it is never logged, put on a span or used as a metric attribute. See ADR-0015.

## Derived recording state

Not stored: the SQL view `v_recording_status` exposes `transfer_state` and `pipeline_stage`, each evaluated top-down, first match wins.

- `transfer_state`: `failed` (status `failed`) → `transferring` (status `discovered`) → `archived` (`archive_path` set) → `not_on_recorder` (origin `backfill`, `archive_path` null) → `archive_pending` (origin `device`, `archive_path` null).
- `pipeline_stage`: `discarded` (`discarded_at` set) → `failed` (latest job of any kind is `failed`) → `transcribing` / `tagging` (a job of that kind is `queued` or `running`) → `tagged` (a `pending` suggestion exists) → `reviewed` (assignment set) → `transcribed` (a `done` transcript) → `transferred`.
- Columns of `v_recording_status` (defined in `db/views.py`, created by migration `0001`, read through a separate SQLAlchemy registry so `Base.metadata` never creates it): `recording_id`, `transfer_state`, `pipeline_stage`, `error_code`, `error_message`, `latest_job_id`, `latest_job_kind`, `latest_job_status` (the recording's job with the highest `jobs.id`), `done_transcript_id`, `pending_suggestion_id` (newest `pending` suggestion), `has_active_job` (a `transcribe` or `tag` job is `queued` or `running`).
- `error_code` / `error_message`: when the latest job is `failed`, they are that job's `error_code` and `last_error`. Otherwise `error_code` is `recordings.error_code`, or `archive_error` when `recordings.archive_error` is set, and `error_message` is `recordings.archive_error` (so a transfer failure such as `verify_mismatch` has a code and no message in the view; the message lives on its `transfer_items` row).
- Discard clears the assignment in the same transaction; un-discard does not restore it, so the recording returns to `transcribed` and can be re-tagged.

## Migrations

Alembic, with `alembic.ini` at the repository root (`script_location = src/voiceintake/db/migrations`; the URL comes from `voiceintake.config`, i.e. `DATABASE_URL` or the `POSTGRES_*` parts).

| Revision | Does |
| --- | --- |
| `0001_initial` | Every table, constraint and index above, the deferred `fk_recordings_assigned_review`, and the `v_recording_status` view. IDs default to PostgreSQL 18 `uuidv7()`. |
| `0002_seed_categories` | Inserts `Journal` (`journal`), `Article` (`article`) and `VoiceIntake` (`project`) at version 1 with `origin=seed` and their `category_versions` rows. Idempotent (`ON CONFLICT DO NOTHING`); the downgrade deletes only those three. |
| `0003_jobs_active_unique` | Partial unique index `uq_jobs_active`. |
| `0004_job_claim_tokens` | `jobs.claim_token`. |
| `0005_review_signals` | M3. `reviews.method` (with `ck_reviews_method`), `reviews.transcript_issue`, `reviews.note` and `tag_suggestions.input_sha256`. Existing rows stay valid (defaults and nulls); the downgrade drops the columns and the check. |
| `0006_review_undone` | M3. Nullable `reviews.undone_at`. Backfill: every discard review that was un-discarded gets `undone_at = now()` (the real un-discard time was never stored): all discard reviews of a recording that is not discarded, and on a discarded recording those older than its `discarded_at` (the first discard of a cycle sets `discarded_at` to its own `reviewed_at`, later ones keep it); every other row stays null. The downgrade drops the column. |
| `0007_transcript_supersede_reason` | ADR-0022. Nullable `transcripts.supersede_reason`, filled for the rows already `superseded` (the backfilled `small.en` imports) with `imported by backfill: faster-whisper small.en`, then `ck_transcripts_supersede_reason`. The downgrade drops the check and the column. |
| `0008_worker_status` | ADR-0022. Table `worker_status` (one row keyed `worker`). The downgrade drops the table. |

Run them with `python -m voiceintake.db.migrate` (what the `migrate` Compose service does; it prints `migrate: database is at head`, exits 1 if the database is unreachable), or `uv run alembic upgrade head` from the repo root with a reachable `DATABASE_URL`. An empty `POSTGRES_PASSWORD` produces a connection failure, so a missing password in `.env` shows up as `migrate` exiting 1.

## Status enums

| Table.column | Values |
| --- | --- |
| `transfer_runs.status` | `running`, `succeeded`, `partial`, `failed`, `aborted` |
| `transfer_items.copy_outcome` | `copied`, `duplicate`, `retried`, `failed` |
| `transfer_items.archive_outcome` | `archived`, `archive_failed`, `not_attempted` |
| `recordings.status` | `discovered`, `verified`, `archived`, `failed` |
| `transcripts.status` | `running`, `done`, `failed`, `superseded` |
| `worker_status.stt_state` | `starting`, `ready`, `model_missing`, `config_error` (ADR-0022) |
| `tag_suggestions.status` | `pending`, `reviewed`, `superseded` |
| `tag_suggestions.bucket` | `high`, `low`, `new` |
| `reviews.action` | `accept`, `change`, `accept_new`, `reject_new`, `discard` |
| `reviews.method` | `single`, `bulk` (M3) |
| `jobs.status` | `queued`, `running`, `done`, `failed` |
| `categories.origin` | `seed`, `suggested`, `human` |
| `categories.kind` | `journal`, `article`, `project` |
| `v_recording_status.transfer_state` | `transferring`, `archived`, `archive_pending`, `not_on_recorder`, `failed` (precedence in D7) |
| `v_recording_status.pipeline_stage` | `transferred`, `transcribing`, `transcribed`, `tagging`, `tagged`, `reviewed`, `discarded`, `failed` (precedence in D7) |

## Error codes

`error_code` columns, the `vi.error_code` span attribute and 422 field errors.

| Code | Where | Meaning |
| --- | --- | --- |
| `stale_run` | `transfer_runs` | A `running` run found while acquiring the lock; marked aborted. |
| `device_removed` | `transfer_runs`, `recordings`, `transfer_items` | EIO/ENOENT from the device mid-run. |
| `io_error` | `transfer_runs`, `recordings`, `transfer_items`, `transcripts`, `jobs` | Any other read/write failure; also a non-device-loss discovery error, which fails the run. For a `transcribe` job, a missing or unreadable raw file (`OSError`); the job is requeued with backoff until `JOB_MAX_ATTEMPTS`. For a `tag` job (M3), the recording has no `done` transcript, or its JSON sidecar is missing, outside `TRANSCRIPTS_DIR` or not a valid transcript (the job fails at once), or the sidecar cannot be read (`OSError`; requeued with backoff). |
| `verify_mismatch` | `recordings` | Destination hash or size differs from the source. |
| `archive_error` | `recordings.archive_error` (message), `transfer_items` | Move into `ARCHIVE/` failed; recording stays `verified`. |
| `db_error` | `transfer_runs`, CLI output | Database error. At start of `vi transfer` the command exits 1 before touching the device; mid-run it ends the run `failed`. |
| `decode_error` | `transcripts`, `jobs` | Audio could be read but not decoded, or held no samples. The job fails at once (no retry): the file will not decode next time either. |
| `transcribe_error` | `transcripts`, `jobs` | The engine failed with something other than a decode or file-system error (`io_error` covers `OSError`). The job is requeued with backoff until `JOB_MAX_ATTEMPTS` (round 8 Q2). Also set, on deferred queued jobs, when the engine cannot be created because of a configuration error (unknown `STT_ENGINE`, an `STT_MODEL` other than the baked model); the worker reports `config_error`, writes nothing and does not retry that until restarted. |
| `lease_expired` | `transcripts`, `jobs` | Reaper found an expired lease; transcript failed, job requeued (or failed once `max_attempts` is used up). |
| `model_missing` | `jobs` | ADR-0022. The model folder baked into the worker image is missing, incomplete or for another revision. Set on queued transcribe jobs while the worker has no engine: they are deferred by 60 s with the attempt given back (`queue.defer`), so they never exhaust their attempts, and the code clears once the engine is up. The worker reports `stt_state = model_missing`. |
| `model_download_failed` | `jobs` | Kept for rows written before the model shipped in the image (ADR-0013, superseded by ADR-0022); the worker no longer downloads and never sets it. |
| `invalid_output` | `jobs` | M3. Classifier output still invalid after `TAG_MAX_REPAIRS` (`jobs.last_error` holds the validation log as JSON), or any other classifier failure that retrying cannot fix: a provider 400 or refusal (`last_error` is the exception type and HTTP status only, never its message), or no active category to classify against. The job fails at once; the old pending suggestion stays. |
| `llm_unavailable` | `jobs` | M3. 429, 5xx, timeout or connection error on a model call after `LLM_TRANSPORT_RETRIES` retries; the job is requeued with backoff and fails with this code when `JOB_MAX_ATTEMPTS` is used up. |
| `auth_error` | `jobs` | M3. Claude API key missing (`ANTHROPIC_API_KEY` unset or blank, checked before any call) or rejected (401, 403). The job fails at once, with no retry. |
| `unknown_key`, `duplicate_alternative`, `confidence_range`, `confidence_order`, `empty_rationale`, `reserved_name`, `duplicate_name`, `invalid_kind`, `empty_description`, `name_too_long`, `schema_error` | `validation_log` entries | Validator error codes (D5). |
| `stale_status` (409), `stale_version` (409), `reserved_name` (422), `duplicate_name` (422), `category_inactive` (422), `not_found` (404), `validation_error` (422) | API | Error model. `validation_error` is returned for any request-validation failure (bad query, path, body or `cursor`) with the offending `field`, and by the category service for an empty or over-long name, an unknown kind or an empty description; `http_error` is the generic code for other framework HTTP errors (it is a response code only, not in `ErrorCode`). `db_error` (503 `database unavailable` for a lost connection, else 500 `database error`) is also an API response code; its span carries the exception type only, never the driver message, which can hold a bound review note. |
