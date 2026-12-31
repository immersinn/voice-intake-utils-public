# Logical architecture

Status: implemented (M1, M2, M3, M4); the model comparison tool (below) is implemented through M6 of `compare-transcription-models`; re-transcription, the baked model and the worker status are built in M1 of `adopt-fluid-speech-pro` (ADR-0022) and adopted on the live stack in its M2 (2026-12-15)

Milestone 1 parts (platform, database, observability, transfer, status API/UI) are implemented; gate M1 passed 2026-11-16 (UAT in `questions/uat-m1.md`). Milestone 2 parts (transcription flow) are implemented; gate M2 passed 2026-11-19 (UAT in `questions/uat-m2.md`). Milestone 3 parts (tag loop, classifier graph, review and categories flows) are implemented; gate M3 passed 2026-11-21 (UAT in `questions/uat-m3.md`).

Source change: `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope` (design D2, D5, D5a, D8-D13). Requirements: `openspec/specs/`.

## Services and responsibilities

| Service | Code | Responsibility |
| --- | --- | --- |
| `api` | `src/voiceintake/api/` | REST endpoints (see `docs/interfaces.md`); serves audio and transcripts read-only. Cannot see the recorder, so it never starts transfers, and never calls the classifier: a re-tag only queues a `tag` job for the worker (M3). Review decisions and category edits are single transactions in the API (`api/routers/review.py`, `categories.py`, rules in `tagging/categories.py`). |
| `worker` | `src/voiceintake/worker/`, `stt/`, `tagging/` | Two loops claiming jobs from the `jobs` table: `transcribe` (`TRANSCRIBE_CONCURRENCY`, default 1) and `tag` (`TAG_CONCURRENCY`, default 2). Heartbeat extends `jobs.lease_until` every `JOB_HEARTBEAT_S`; a reaper requeues only jobs whose lease has expired. Publishes the `vi.review.pending` gauge every `METRICS_GAUGE_S`. The only service that loads the STT model, which is baked into its own image (`vi-worker`). It runs the reaper loop (every 5 s, in `worker/__main__.py`, which also touches `/tmp/vi-worker-alive` for the Compose healthcheck), one `engine-init` thread, `TRANSCRIBE_CONCURRENCY` `transcribe-N` threads (M2; `worker/transcribe.py`) and `TAG_CONCURRENCY` `tag-N` threads (M3nding; `worker/tag.py`). The engine is created on the background thread so the reaper and liveness file keep ticking while the model loads; while creation fails with `model_missing` (the baked folder is missing or incomplete) it is retried every 60 s and the transcribe threads defer each claimed job with that code, giving the attempt back, so the Status page shows why. An engine configuration error (`STT_MODEL` other than the baked model, unknown `STT_ENGINE`) is not retried: the worker reports `config_error` and defers jobs with `transcribe_error`. The worker writes a status row (`worker_status`: start time, last seen, model identity, `stt_state` `starting`/`ready`/`model_missing`/`config_error`) at start, every 5 minutes and at once on a state change (`worker/status.py`); the api reads it for `GET /api/health` and the Status page banner. A `transcribe` job for a recording whose `done` transcript is outdated replaces it (Re-transcription, below). A finished transcription enqueues the `tag` job for the new transcript. Each `tag-N` thread builds its own classifier graph around a LangChain chat model and runs `process_one_tag`; if the model cannot be built (an unknown `LLM_PROVIDER`, say) the thread logs `classifier could not be created; retrying in 60s` and the tag jobs wait in `queued`. The `vi.review.pending` gauge is registered at start (`PendingGauge` counts pending suggestions per bucket) and the worker starts the LangChain instrumentation (M3). |
| `cli` | `src/voiceintake/cli.py`, `transfer/`, `api/cli.py` | One-shot `vi` commands (`transfer`, `backfill`, `archive-map` from `transfer/commands.py`; `status` from `api/cli.py`; `transcribe` and, from M3, `tag` from `worker/commands.py`; `version`, `config`). The only service with the device bind mount. |
| `migrate` | `src/voiceintake/db/migrate.py`, `db/migrations/` | One-shot `python -m voiceintake.db.migrate`: checks the database is reachable (exit 1 if not), then runs Alembic to head; `api` and `worker` depend on it completing. |
| `ui` | `ui/` | React SPA served by Caddy, proxying `/api`. |
| `compare` | `src/voiceintake/compare/` | Offline model-comparison tool outside the pipeline (below). Profile `compare`, one-shot, own image, no secrets; `vi compare sample`, `tag` and `signals` run in `cli` (database reads; `tag` also calls the Anthropic API). |
| `postgres` | | System of record and job queue. |
| `otel-collector`, `jaeger` | | Telemetry fan-out; Jaeger only under the `tracing` profile. |

The `SttEngine` interface (`transcribe(audio) -> Segments`) keeps the engine swappable (`stt/engine.py`; `stt/fake.py` holds the test double and `FixtureEngine`, which `STT_ENGINE=fake` builds in a throwaway stack: it reads canned transcripts from `FAKE_FIXTURES` keyed by the audio sha256 and records engine and model `fake`, ADR-0017); the default is `FluidVoice-Labs/fluid-speech-pro-onnx` (a fine-tune of Parakeet-TDT 0.6B v3; engine name `parakeet`) via sherpa-onnx (`stt/parakeet.py`: PyAV decode to 16 kHz mono in `stt/audio.py`, chunks from Silero VAD, offsets restored to whole-recording time). `stt/model_files.py` pins the baked model (repository, commit, the seven recognizer files and the VAD file), finds its files in `/opt/models/fluid-speech-pro`, checks the `.complete` marker and computes the configured model identity without loading the model (ADR-0022); `stt/writers.py` writes the Markdown and JSON files. Parakeet reports no language, so `transcripts.language` stays null.

## Service topology

```mermaid
flowchart LR
  subgraph Host
    DEV[(IC RECORDER<br/>vfat, /run/media/immersinn/IC RECORDER)]
    PATHU[systemd user .path unit<br/>PathExists=mount dir]
    RAW[(./raw-data)]
    TX[(./transcriptions)]
    LOGS[(./logs/otel/*.jsonl)]
  end
  subgraph Compose["docker compose (localhost only)"]
    UI[ui<br/>Caddy + React build :8080]
    API[api<br/>FastAPI :8000]
    WRK["worker (vi-worker image, model inside)<br/>transcribe + tag loops"]
    CLI[cli<br/>one-shot: vi transfer]
    PG[(postgres:18)]
    COL[otel-collector<br/>contrib]
    JG[jaeger v2<br/>profile: tracing]
  end
  CLAUDE[[Anthropic Claude API]]

  PATHU -- "docker compose run --rm cli vi transfer" --> CLI
  DEV -. "bind /run/media/immersinn (rslave), uid 1000" .-> CLI
  CLI --> RAW
  CLI --> PG
  UI -- /api --> API
  API --> PG
  API -- serve audio/md --> RAW & TX
  WRK --> PG
  WRK -- read --> RAW
  WRK -- write .md/.json --> TX
  WRK -- "worker_status every 5 min" --> PG
  WRK -- LangChain --> CLAUDE
  API & WRK & CLI -- OTLP/HTTP 4318 --> COL
  COL -- file exporter --> LOGS
  COL -- OTLP --> JG
```

## Classifier graph

A self-contained LangGraph `StateGraph` in `src/voiceintake/tagging/graph.py` (M3). Validation and repair are graph nodes. The worker runs the compiled graph for every `tag` job; `vi tag` and the API re-tag action only queue those jobs, so all three go through the same component. The graph reads no database and no file and writes nothing: the worker passes a `ClassifierInput` and stores the `ClassificationResult`.

```mermaid
flowchart LR
  S([start]) --> P[build_prompt]
  P --> C[classify]
  C --> V{validate}
  V -->|valid| F[finalize]
  V -->|"invalid, repairs left"| R[repair]
  R --> C
  V -->|"invalid, no repairs left"| X[fail_invalid_output]
  F --> E([end])
  X --> E
```

Nodes: `build_prompt` (active categories ordered by UUID, per-request keys `C1..Cn`, classifier fingerprint, `input_sha256` of the first call's messages), `classify` (structured output through the chat model; a `RetryPolicy` of `LLM_TRANSPORT_RETRIES + 1` attempts, backoff doubling from 1 s with jitter, for transport failures only, never `auth_error`), `validate` (pure; span `tagging.validate`), `repair` (appends the model's previous answer and the error list with valid options, at most `TAG_MAX_REPAIRS`; span `tagging.repair`, counter `vi.tagging.repairs`), `finalize` (keys to category UUID and version, bucket; a new-category proposal at or above `TAG_T_HIGH` is logged as a warning without text and stored in bucket `new`), `fail_invalid_output`. Transport retries re-run a call with the same messages and repairs add a conversation turn, so neither uses the other's budget.

## Tagging module

`src/voiceintake/tagging/`, `src/voiceintake/worker/tag.py`, `src/voiceintake/worker/commands.py` (`vi tag`) and the review and categories routers (M3).

| Module | Does |
| --- | --- |
| `schema.py` | The `Classification` answer (`best_existing`, `alternatives`, `new_category?`, `rationale`) built per request with the key enum (`classification_model`), `ClassificationResult`, `SCHEMA_VERSION` (1). Pydantic checks shape only; content rules are in the validator. |
| `prompt.py` | `PROMPT_TEMPLATE` (system and user parts), `render_messages`, `input_sha256`, `repair_request`, and the `excerpt` function the classifier and the review detail both use, so the reviewer sees exactly what the model saw. Changing the template changes the classifier fingerprint. |
| `validator.py` | The pure `validate`: schema, keys sent, distinct alternatives, confidences in [0, 1] and ordered, non-empty rationale, new-category name (1-60 characters, not reserved, not a case-insensitive duplicate), kind and description. Messages never quote the transcript. |
| `versioning.py` | `fingerprint` (pure) and `get_or_create_classifier_version` (race-safe insert, called by the worker only). |
| `graph.py`, `errors.py` | The `Classifier` and the three errors the worker maps to job codes: `LlmAuthError`, `LlmUnavailable`, `InvalidOutput`. |
| `categories.py` | The category service: create, versioned edit under `FOR UPDATE`, flagging, usage counts. It never commits; its `CategoryError` becomes 404, 409 or 422 in `api/errors.py`. |
| `worker/tag.py` | `create_chat_model`, `create_classifier`, `process_one_tag`, `PendingGauge`. |

Behaviours:

- **LangChain only.** The model is `init_chat_model(LLM_MODEL, model_provider=LLM_PROVIDER, max_retries=0, max_tokens=4096)` wrapped with `with_structured_output(..., method="json_schema", include_raw=True)`. With `LLM_PROVIDER=fake` the same graph runs around the fake chat model in `tagging/fake_llm.py`, which answers from the same fixture file (ADR-0017); nothing else in the flow changes. The application never imports or calls the Anthropic SDK. Provider errors are classified through `langchain_core`'s `ModelError` types (`ModelAuthenticationError` and `ModelPermissionDeniedError` are `auth_error`; a retryable `ModelError`, a `TimeoutError` or `ConnectionError`, or an HTTP status of 429 or 500 and up is transport), with a status-code fallback for other providers. `max_retries=0` because the graph owns retries; `max_tokens` is explicit because the model's own default makes the SDK demand streaming, and thinking counts against it. The model keeps its default effort. ADR-0014.
- **Outside the transaction.** The graph runs with the lease heartbeat going and no database transaction open. The result is stored in one transaction that first locks the job's claim (`StaleClaim` drops the result of a reaped worker) and share-locks the recording's `discarded_at`: a recording discarded while the model ran ends the job `done` with nothing stored. Likewise, when its transcript was replaced by a re-transcription while the model ran, it stores nothing, completes the job and queues one for the recording's current `done` transcript. Otherwise it creates or finds the classifier version, supersedes every `pending` suggestion of the recording (across all its transcripts), inserts the new one (with `input_sha256`, tokens, `repair_attempts`, `validation_log` and the `trace_id`) and finishes the job.
- **Job outcomes.**

  | Outcome | Job result |
  | --- | --- |
  | valid answer | `done`; suggestion `pending` in bucket `high` (confidence at or above `TAG_T_HIGH`), `low`, or `new` (a proposal) |
  | recording discarded | `done`, nothing stored |
  | `ANTHROPIC_API_KEY` unset or blank, or the provider answers 401 or 403 | `failed` `auth_error`, no retry |
  | transport failure after `LLM_TRANSPORT_RETRIES` retries | requeued with backoff, `failed` `llm_unavailable` at `JOB_MAX_ATTEMPTS` |
  | still invalid after `TAG_MAX_REPAIRS` repairs | `failed` `invalid_output`, the validation log in `last_error`, tokens still counted |
  | any other classifier error (a 400, a refusal), or no active category | `failed` `invalid_output` at once; `last_error` is the exception type and HTTP status only |
  | no `done` transcript, or its JSON is missing or invalid | `failed` `io_error` at once; an unreadable file (`OSError`) is requeued with backoff |

  A failed job leaves the old pending suggestion untouched. Retry is `POST /api/recordings/{id}/retry` or `vi tag --transcript ID`.
- **Review is the only writer of assignments.** A decision locks the suggestion, the recording and the category, writes the review, marks the suggestion `reviewed` and sets or clears the assignment in one transaction, then counts `vi.review.decisions`. Bulk accept does the same for many items, all or none, and skips flagged, already assigned, discarded and inactive-category items. A flagged item ("category edited") is derived on read from the category's current version; edits never touch assignments or re-tag by themselves.

## Data flow

```mermaid
flowchart TD
  A["REC_FILE/**/*.mp3 on device, minus RADIO01"] -->|copy + sha256 verify| B["raw-data/{recording_id}.mp3"]
  A -->|move after verify, rename to ID| A2["ARCHIVE/{recording_id}.mp3 on device"]
  A -.original path.-> R[(recordings.device_path)]
  B -->|decode + STT| C["transcriptions/{recording_id}.md + .json"]
  C -->|first N chars + categories + folder hint| D{{Claude via LangChain}}
  D --> E[(tag_suggestions: best, confidence, alternatives, proposed new)]
  E -->|bucket high / low / new| F[Review UI]
  F -->|decision| G[(reviews → recordings.category_id / discarded_at)]
  F -->|accept_new| H[(categories +1, v1)] -->|new fingerprint| I[(classifier_versions)]
  CP[Categories page] -->|edit → version+1| H2[(categories / category_versions)] -->|new fingerprint| I
  H2 -->|current descriptions| D
  B & C & E & G --> S["v_recording_status → Status page"]
  subgraph Telemetry
    T1["spans/logs/metrics from cli, api, worker"] --> T2[otel-collector] --> T3[logs/otel/*.jsonl]
    T2 -.profile tracing.-> T4[Jaeger UI :16686]
  end
```

Every failure writes an `error_code` and message to the owning row, sets the span status to ERROR with `vi.error_code`, increments the matching counter and shows on the Status page failure filter. Codes are in `docs/data-model.md`.

## Re-transcription and worker status

A `done` transcript is current when its model identity equals the configured one and outdated otherwise (`docs/data-model.md`). `vi transcribe --outdated` queues a `transcribe` job per outdated recording (not discarded, no active job); the worker replaces the transcript in one transaction and the note is tagged again. The decisions are in ADR-0022.

```mermaid
sequenceDiagram
    participant U as User (vi CLI)
    participant Q as Job queue
    participant W as Worker (transcribe)
    participant FS as transcriptions/
    participant T as Worker (tag)
    U->>Q: vi transcribe --outdated
    Q->>W: claim transcribe job
    W->>W: current done transcript? then finish, no work
    W->>W: insert version N+1 running
    W->>W: baked recognizer, VAD chunks
    W->>FS: copy old files to _superseded/id.vN
    W->>FS: write id.md and id.json
    W->>Q: old row superseded with reason, new row done, tag job queued (one commit)
    Q->>T: claim tag job
    T->>T: classify the new transcript
    T->>T: transcript still done? store suggestion, supersede the note's other pending suggestions
```

The api and the worker never talk to each other: both use Postgres. The worker reports its state in the one-row `worker_status` table, and `GET /api/health` and the Status page banner read it.

```mermaid
flowchart LR
    UI["ui: status page"] -->|"HTTP /api"| API["api (vi-py image)"]
    CLI["cli (vi-py image)"] -->|SQL| PG[("postgres")]
    API -->|SQL| PG
    W["worker (vi-worker image, model inside)"] -->|"SQL: claim jobs, write results"| PG
    W -->|"SQL: worker_status at start, every 5 min, on a state change"| PG
    DH["Docker healthcheck"] -.->|"reads /tmp/vi-worker-alive"| W
```

The state `ok` means the row was written within 11 minutes; `stale` and `never_seen` show the "worker not running" banner, and a `stt_state` other than `ready` shows "worker cannot transcribe". The Docker healthcheck is separate: it only says the worker process is looping.

## Transfer module

`src/voiceintake/transfer/`, driven by `vi transfer`, `vi backfill` and `vi archive-map` (`commands.py`).

| Module | Does |
| --- | --- |
| `device.py` | Locates the recorder (`DEVICE_MOUNT_ROOT/DEVICE_LABEL`, or `--device PATH`; it must contain `REC_FILE/`), reads the volume UUID as `device_id`, and discovers audio files at any depth under `REC_FILE/`. Folder exclusion (`DEVICE_EXCLUDE_FOLDERS`) is case-insensitive; extensions are matched case-insensitively. `source_folder` is the file's immediate parent folder name. `recorded_at` is parsed from a `YYMMDD_HHMM` stem in `TZ` and stored as UTC, null when the name does not match. |
| `copy.py` | Streaming SHA-256, crash-safe copy (`.{id}.tmp`, fsync, rename), the device-loss rule and the sweep of leftover `*.tmp` in `raw-data/`. |
| `archive.py` | Moves a transferred file into the flat `ARCHIVE/` folder on the device as `<id>.<ext>` (`__dup<N>` for repeat copies), fsyncing the directories. Never deletes. |
| `run.py` | Orchestrates one run: lock, stale-run abort, discover, per-file hash, dedup, copy, verify, archive, ledger, totals, manifest. |
| `manifest.py` | Renders and atomically rewrites `raw-data/manifest.csv` (`recording_id, sha256, original_name, device_path, archive_path, recorded_at, origin`, sorted by ID) under an `flock` on `raw-data/.manifest.lock`, held from the database read to the replace, so overlapping writers (a backfill during a transfer) cannot publish an older snapshot last; `vi archive-map` prints the same rows. |
| `backfill.py` | One-time import of an existing folder (below). |
| `commands.py` | Typer commands, telemetry init and shutdown, exit codes. |

Behaviours of a run:

- **Lock.** `pg_try_advisory_lock(hashtext(device_id))` on a dedicated connection held for the whole run. If it is taken the command prints `run in progress` and exits 0. A `running` run for the same device found after acquiring the lock is marked `aborted` with `stale_run`.
- **Fail fast.** `vi transfer` checks the database (`SELECT 1`) before touching the device; if it is unreachable it prints `db_error: database unreachable` and exits 1.
- **Per-file commits.** Every file is committed on its own (the `discovered` row, then `verified`/`archived`, then the `transfer_items` row), so an aborted run keeps everything finished before it.
- **Dedup and retry.** A hash matching a `verified` or `archived` recording is a `duplicate` (archive only); a match against `failed` or a stale `discovered` row reuses the row and is counted as `retried`. `transfer_runs.copied` counts `copied` plus `retried` items.
- **Backfilled recording seen on the recorder.** When a duplicate fills a missing `recordings.device_path` (the recording was backfilled, so it had none), the transfer also rewrites the `device_path` line of the `done` transcript's `.md` front matter, atomically and nothing else, so the front matter equals the database again (the JSON sidecar has no such field). It does this under the recording's row lock, which the transcribe job also holds from reading `device_path` to its commit, so either order ends consistent. A missing or unparsable transcript file logs a WARNING (recording id and exception type) and does not fail the transfer; `cli` mounts `transcriptions/` read-write for this.
- **Device loss.** An `OSError` with errno `EIO`, `ENOENT`, `ENXIO`, `ENODEV` or `ESTALE` is `device_removed` only when the device root directory is no longer a directory at that moment; any other error is `io_error`. A `device_removed` item aborts the run (status `aborted`, `error_code` `device_removed`, exit 1). A discovery failure that is not device loss ends the run `failed` with `io_error`.
- **`db_error` mid-run.** A `SQLAlchemyError` while processing files rolls the session back, stops the loop and ends the run `failed` with `db_error`; files finished earlier keep their state, and the next run picks up the rest. Writing the manifest afterwards is best effort (a failure is logged only).
- **Archive failure.** The recording stays `verified`, `recordings.archive_error` is set, the item gets `archive_failed` and the run ends `partial` (exit 2); a later run finds the same hash, sees `archive_path` is null and retries the move. For a repeat copy of already archived content a failed archive sets no `archive_error`.
- **Final status.** `aborted` on device loss; `failed` on `db_error`, a discovery error, or when every file failed; `partial` when some copy or archive failed; otherwise `succeeded`. Exit codes are in `docs/interfaces.md`.
- **Enqueue.** A newly verified recording enqueues a `transcribe` job in the same transaction (`db/queue.py` returns the existing queued or running job instead of a second one).
- **Backfill.** `vi backfill <dir>` registers each audio file in `<dir>` that is not already known by hash as an `origin=backfill` recording (`status=verified`, no device path), renaming it in place when `<dir>` is `RAW_DATA_DIR` or moving it into `RAW_DATA_DIR` as `<id>.<ext>` otherwise, enqueues a transcribe job, and, when `TRANSCRIPTS_DIR/<original stem>.md` exists, moves it to `transcriptions/_superseded/<id>.v1.md` and records transcript version 1 (`superseded`, engine `faster-whisper`, model `small.en`). It commits per file, rewrites the manifest and is idempotent.

## Job queue semantics

Implemented in `src/voiceintake/db/queue.py`; the `transcribe` handler (M2) and the `tag` handler (M3) both use it the same way (claim token, heartbeat, `StaleClaim` on a lost lease, `fail_or_requeue` with backoff).

- **Enqueue** returns the existing queued or running job of the same kind for a recording rather than creating a second one.
- **Claim** selects the oldest runnable job (`status=queued`, `run_after <= now()`, ordered by `run_after`, `id`) with `FOR UPDATE SKIP LOCKED`, sets `running`, increments `attempts`, assigns a fresh `claim_token` UUID, sets `lease_until = now + JOB_LEASE_S`, and **commits** immediately so other workers see it. Transcription worker state transitions validate both the attempt number and token; retries can reset the attempt number without reviving an obsolete worker.
- **Heartbeat** runs on a background thread with its own session and commits `lease_until = now + JOB_LEASE_S` every `JOB_HEARTBEAT_S`, validating the claim token as well as the attempt number; a failed beat is logged and retried at the next interval.
- **Retry with backoff.** `fail_or_requeue` requeues with `run_after = now + 30 s * 2^(attempts-1)` while `attempts < max_attempts` (`JOB_MAX_ATTEMPTS`), otherwise marks the job `failed` and keeps the attempts. A user retry (`POST /api/recordings/{id}/retry`) resets `attempts` to 0, `run_after` to now and clears `error_code`, keeping `last_error`.
- **Reaper.** `reap_expired` takes every `running` job whose `lease_until` has passed (`SKIP LOCKED`), fails the recording's stale `running` transcript with `lease_expired` for `transcribe` jobs, and requeues the job with `error_code=lease_expired`, a `last_error` note and `run_after = now` (no backoff). The attempt consumed by the claim still counts toward `max_attempts`. An exhausted `tag` job that names a transcript a re-transcription replaced is re-pointed at the current `done` transcript and queued afresh rather than failed.

## Telemetry behaviour

`src/voiceintake/telemetry.py`: one `init_telemetry(service)` per process creates tracer, meter and logger providers exporting OTLP/HTTP, wrapped in fallback exporters that share one process-wide decision. A failed OTLP export of any signal switches traces, metrics and logs to the local file `logs/otel/<service>-<pid>.jsonl`; after a 60 s cooldown the next export tries OTLP again, and a success switches back. An empty `OTEL_EXPORTER_OTLP_ENDPOINT` starts in file mode. Logs also go to stdout as one JSON object per line. The CLI commands call `shutdown_telemetry()` on exit so short runs flush their spans. Metrics export every 10 s; the worker exports every `METRICS_GAUGE_S` (30 s), so the pending gauge is reported once per export.

M3 added three rules, all about keeping text out of telemetry and not losing a failure silently (ADR-0016). `instrument_langchain()` (worker only) starts OpenLLMetry's LangChain instrumentation and forces `TRACELOOP_TRACE_CONTENT=false` and `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=metadata_only`, so spans carry token usage and latency but no prompt, transcript or completion. API request spans and `http.server.*` metrics come from FastAPI's built-in telemetry; the contrib FastAPI instrumentor was removed, with `telemetry.UNTRACED_PATHS` still passed as the built-in `exclude` hook. Health checks are not traced, so a failed probe is logged at WARNING with the exception type only; a database error on any other request records only the exception type on its span, because a driver message carries the failed statement and its bound parameters, which can be a review note.

## Model comparison (offline, outside the pipeline)

Status: implemented through M6 of `compare-transcription-models` (candidate transcription, metrics, the review tooling, `tag`, `signals` and `report`). Plan (archived): `openspec/changes/archive/2026-12-12-compare-transcription-models/` (design D1, D3, D4, D6, D12).

The tool answers "would another speech model transcribe my recordings better than the pinned Parakeet?" without a human reference transcript. It is not part of the pipeline: no job, API route, UI page or worker thread uses it, it holds no secrets, and it never changes a recording, transcript, category or review (the database is read in a read-only transaction by `sample` only). It writes under `comparisons/<run_id>/` and its model cache. Commands and files: `docs/interfaces.md`; operation: `docs/runbook.md`; containers: `docs/architecture/physical.md`.

```mermaid
flowchart LR
    DB[("postgres<br/>read-only")] --> S["vi compare sample<br/>(cli service)"]
    S --> SJ["comparisons/RUN/sample.json"]
    HF(["Hugging Face<br/>network, fetch-models only"]) --> F["vi compare fetch-models<br/>[--seed-from DIR]"]
    SEED[/"seed folder"/] -.-> F
    F --> MC[("compare-model-cache<br/>models/KEY, vad/")]
    SJ --> R["vi compare run RUN<br/>(compare service, offline)"]
    MC --> R
    TR[/"transcriptions/*.json<br/>baseline, read-only"/] --> R
    AU[/"raw-data/ audio<br/>read-only"/] --> R
    R --> H["hyp/MODEL/ID.json<br/>(baseline copy + candidates)"]
    R --> RJ["run.json<br/>(params, pair statuses)"]
    H --> M["vi compare metrics RUN<br/>(compare service, offline, no model)"]
    RJ --> M
    SJ --> M
    M --> SP["spans.jsonl<br/>(contains text)"]
    M --> MJ["metrics.json<br/>(no text)"]
    SP --> RF["vi compare review-files RUN<br/>(compare service, offline)"]
    MJ --> RF
    RF --> RV["review/ID.md<br/>(contains text)"]
    RF --> KJ["key.json<br/>(no text, label to model)"]
    RV --> AG["agent grading pass<br/>(never opens key.json)"]
    AG --> RV
    RV --> CL["vi compare clips RUN<br/>(compare service, offline)"]
    AU --> CL
    CL --> CW["clips/SPAN.wav<br/>(audio)"]
    CL --> RV
    RV --> UA["user answers"]
    UA --> RV
    RV --> AP["vi compare apply-review RUN<br/>(compare service, offline)"]
    KJ --> AP
    SP --> AP
    AP --> VJ["verdicts.jsonl<br/>(may contain text)"]
    VJ --> RP["vi compare report RUN [--aggregate-only]<br/>(compare service, offline, no database)"]
    MJ --> RP
    SP --> RP
    RJ --> RP
    RP --> RM["report.md<br/>(contains text: appendix)"]
    RP --> RA["report-aggregate.md<br/>(no text; published)"]
    DB2[("postgres<br/>read-only")] --> T["vi compare tag RUN<br/>(cli service, Anthropic API)"]
    SJ --> T
    RJ --> T
    H --> T
    ANT(["Anthropic API<br/>tag only"]) <--> T
    T --> TG["tags.jsonl<br/>(no text)"]
    T --> TS["tags-summary.json<br/>(no text)"]
    DB3[("postgres<br/>read-only")] --> SG["vi compare signals RUN<br/>(cli service)"]
    SJ --> SG
    SG --> SIG["signals.json<br/>(no text)"]
    TS --> RP
    SIG --> RP
```

- **Sample.** `sample` draws up to `--limit` recordings (default 20), seeded by the run id, grouped as reviewed, other and discarded; only recordings whose latest `done` transcript came from the pinned baseline model qualify. `sample.json` holds ids, hashes, durations, original file names and counts, no transcript text.
- **Run.** `run` checks every precondition before writing anything, then copies the baseline transcripts into `hyp/`, re-runs the production VAD per recording to confirm the cuts, and then loads **one candidate model at a time** and transcribes every recording on the baseline's cuts. The unit of work and of resume is one (model, recording) pair: its file is written by temp file and rename, then marked `done` in `run.json`. A failed pair (`decode_error`, `engine_error`, `cut_too_long`, `audio_changed`, `no_baseline_transcript`) is recorded and does not stop the others; `--resume` skips finished pairs and refuses when the revision, decoding parameters, library versions or `STT_CHUNK_MAX_S` changed.
- **Models.** Pinned by revision in `src/voiceintake/compare/registry.py`; engines (sherpa, faster-whisper, transformers) are adapters in `compare/engines/` that import their libraries only when a model loads, so the command group loads in the production image. After `fetch-models` nothing touches the network.
- **Metrics.** `metrics` (`compare/evaluate.py`) is a pure offline pass over `sample.json`, `run.json` and `hyp/`; it loads no model and needs no network. A recording enters only when every model's pair is done and readable and all models have the same segments; the others are listed as excluded with a reason (`pairs_not_done`, `hyp_unreadable`, `segments_differ`). Each hypothesis is normalised with the Whisper English normaliser (`normalize.py`, per word and on the full string, with the vendored spelling map `english_spelling.json`), then aligned word by word against the baseline as a pivot with rapidfuzz opcodes (`align.py`, `aligned.py`). `spans.py` finds the discrepancy spans and classes and tags them (`formatting`, `filler`, `minor`, `material`; `domain_term`, `hallucination_suspect`). `metrics.py` derives pairwise WER, unanimity, a leave-one-out majority with one vote per family and `contested` columns, the int8 against fp32 quantisation comparison (only when both are in the run), span counts, pathology flags on the raw text (`pathology.py`: n-gram loops, long character runs, empty and length-outlier segments), character-run distribution and decoder confidence. `lexicon.py` and `glossary.txt` hold function words, fillers and glossary matching. Output: `spans.jsonl` (holds transcript text, git-ignored) and `metrics.json` (counts, ids and rates, no text).
- **Adjudication.** `review-files` (`compare/review.py`) turns the `material` and `minor` spans of `spans.jsonl` into one Markdown file per included recording (`review/<id>.md`: a section per material span, one table for the minor spans) and writes `key.json`, with a sha256 per reviewed span of the fields its entry is rendered from, so a graded file is kept and applied only while its spans are unchanged. Labels `a`, `b`, ... come from a seeded shuffle of the sorted model keys, per recording, so the same run always gives the same key, and a grader does not see which model is which. The agent grading pass runs on the user's request, fills the agent fields from the file's text alone and never opens `key.json`. `clips` (`compare/clips.py`) cuts a padded WAV for every `low`-confidence span and, after the user's pass, every span answered `unsure`, from the read-only audio, and fills only the `Clip` field; `clips/index.json` records what each clip was cut from, so a clip is reused only while its span and audio are unchanged. The user answers (blank accepts the agent's default; labels; `none: <text>`; `unsure`). `apply-review` (`compare/adjudicate.py`) validates every file, maps labels to models through `key.json` and writes `verdicts.jsonl` all or nothing; an `unsure` span is `unresolved` until the user re-answers it and applies again. The parser reads the fields only, never the texts. The review files, the clips and `verdicts.jsonl` hold text or audio and stay in `comparisons/`; `key.json` holds none.
- **Tag.** `tag` (`compare/tag.py`, `compare/tag_input.py`) asks whether each model's transcript would have led the tagger to the category the reviewer chose. For each sampled recording whose current assignment comes from a review of a baseline-transcript suggestion, it rebuilds the classifier input from stored rows with the production functions of `voiceintake.tagging` (checked against the suggestion's `input_sha256`), then classifies each model's excerpt `--repeats` times (default 3), one call after another, with the production LangGraph classifier and the reviewed suggestion's classifier version. One chat-model factory (`make_chat_model`) builds the model from that version's provider and model through LangChain (ADR-0014). It reads the database in a read-only transaction, writes nothing to it, and writes `tags.jsonl` and then `tags-summary.json`, which holds the sha256 of that `tags.jsonl` so a run that fails between the two writes is detectable (ids, numbers and enum values; no text). The baseline's repeats give the noise floor against which a model's difference is read. Ineligible recordings (`no_review`, `discarded`, `review_on_other_transcript`, `no_input_hash`, `input_mismatch`, `baseline_copy_mismatch`) are counted with a reason, not tagged. Two recordings in a row whose every call the provider fails stop the run with no output, so an outage never replaces earlier results, while one excerpt or one recording the provider refuses fails only its own pairs.
- **Signals.** `signals` (`compare/signals.py`) reads the database in one read-only transaction and writes `signals.json`: per production transcript model and version, the transcription failure rate and real-time factor, the tagging bucket shares and repair share, and the review discard, override and transcript-issue rates. It makes no model call and needs only `sample.json` from the run folder.
- **Report.** `report` (`compare/report.py`) is a pure offline pass over the run folder and needs no database. It reads `metrics.json`, `spans.jsonl`, `verdicts.jsonl` (already unblinded to model keys by `apply-review`) and the VAD cut counts in `run.json`, and shows the adjudicated `meaning` and `minor` errors per 1,000 words, the win rate on contested spans, domain-term accuracy, the auto-resolved, overridden and unresolved counts, the agent-user agreement, the quantization section, the tag section (`tags-summary.json`, short and information only, with the tagger's noise floor and the anchoring caveat) and the pipeline signals (`signals.json`, every group), and then the recommendation by the decision rule (fewest `meaning` errors per 1,000 words, no margin; ties by `minor` errors, pathology flags, the baseline, the real-time factor) with 95 % bootstrap intervals seeded from the run id, which are information and do not change it. It states the shared-error blind spot, the cut-context caveat and the number of chunks the baseline dropped as empty. A missing, unreadable or inconsistent core input (`metrics.json`, `spans.jsonl`, `verdicts.jsonl`) or incomplete adjudication exits 2 and writes nothing; a problem with the tag summary or the signals is a note in its section. `report.md` adds an appendix of the resolved `meaning` spans that decided the recommendation (it holds text and is never committed); `--aggregate-only` writes the text-free `report-aggregate.md`, which `make compare-publish` copies on the host (the container writes only to `comparisons/`) for committing.

## State machines

Recording (transfer lifecycle). `discarded_at` and the category assignment are orthogonal and set only by reviews.

```mermaid
stateDiagram-v2
  direction LR
  state "Recording" as R {
    [*] --> discovered: row inserted (hash known), before copy
    discovered --> verified: copy to tmp, rename, re-hash matches
    discovered --> failed: verify_mismatch / io_error / device_removed
    verified --> archived: move to ARCHIVE/
    verified --> verified: archive_error set (retry next run)
    failed --> discovered: next run reuses the row
    discovered --> discovered: stale after crash, next run re-copies
  }
```

Job:

```mermaid
stateDiagram-v2
  direction LR
  [*] --> queued
  queued --> running: worker claims (SKIP LOCKED, lease)
  running --> running: heartbeat extends lease every JOB_HEARTBEAT_S
  running --> done
  running --> queued: retryable error & attempts < max (backoff)
  running --> failed: fatal error or attempts exhausted
  running --> queued: lease expired (worker crash); reaper fails the stale running transcript first
  failed --> queued: user retry
```

`superseded` is not a job state: it is a `tag_suggestions` status and a transcript status, used by the backfill import (round-4 Q3) and by re-transcription (ADR-0022). Suggestion (M3):

```mermaid
stateDiagram-v2
  direction LR
  [*] --> pending: worker stores the result of a tag job
  pending --> reviewed: review decision or bulk accept (assignment set, or cleared by a discard)
  pending --> superseded: a newer suggestion for the same recording is stored (re-tag, or a re-transcribed note)
```

A `reviewed` suggestion is final: it is never superseded, and a re-tag of a reviewed recording adds a new `pending` suggestion flagged "already reviewed" while the assignment stays until a reviewer decides.

## Sequence: transfer, happy path

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant H as Host (udisks + systemd .path)
  participant C as cli container (vi transfer)
  participant D as Device (vfat)
  participant FS as ./raw-data
  participant DB as Postgres
  participant O as OTel Collector
  U->>H: Plug in recorder
  H->>H: udisks mounts /run/media/immersinn/IC RECORDER
  H->>C: PathExists fires → docker compose run --rm cli vi transfer
  C->>DB: pg_try_advisory_lock(hashtext(device_id)), mark any stale running run aborted(stale_run), INSERT transfer_runs(running)
  C->>FS: delete leftover raw-data/*.tmp
  C->>D: walk REC_FILE/** (mp3, wav), skipping excluded folders (RADIO01)
  loop each file
    C->>D: read + sha256
    C->>DB: SELECT recordings WHERE sha256=?
    alt no row, or row in failed / stale discovered
      C->>DB: INSERT (or reuse) recordings(id=uuid7(), status=discovered, sha256, original_name, device_path, raw_path)
      C->>FS: copy → .{id}.tmp, fsync, rename to {id}.mp3
      C->>FS: re-hash destination, compare hash + size
      C->>DB: UPDATE recordings(status=verified, pulled_at, verified_at), INSERT jobs(kind=transcribe)
    else row in verified / archived
      C->>DB: transfer_items(copy_outcome=duplicate)
    end
    alt recording.archive_path is null (new, backfilled, or archive pending)
      C->>D: rename → ARCHIVE/{id}.mp3 (flat), sync
      C->>DB: UPDATE recordings(status=archived, archived_at, archive_path, device_path if null, archive_error=null)
    else recording already archived (same content found again)
      C->>D: rename → ARCHIVE/{id}__dupN.mp3, sync
      C->>DB: transfer_items.archive_path only, recording unchanged
    end
  end
  C->>DB: UPDATE transfer_runs(succeeded, counts), then unlock
  C->>FS: rewrite raw-data/manifest.csv
  C-->>O: spans transfer.run > transfer.file > {transfer.hash, transfer.copy, transfer.verify, transfer.archive}
```

## Sequences: transfer error cases

The source file on the device is left in place or only moved into `ARCHIVE/`; nothing is deleted.

### Hash mismatch after copy

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant D as Device
  participant FS as ./raw-data
  participant DB as Postgres
  C->>FS: copy to .tmp, then rename
  C->>FS: re-hash destination
  Note over C,FS: hash differs from source
  C->>FS: delete the local copy only
  C->>DB: recordings.status = failed (verify_mismatch), row and ID are kept
  Note over D: source untouched, the next run matches the hash to the failed row and retries the copy
```

### Device unplugged mid-run

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant D as Device
  participant FS as ./raw-data
  participant DB as Postgres
  C->>D: read file
  D-->>C: EIO, ENOENT, ENXIO, ENODEV or ESTALE (and the device root is gone)
  C->>FS: remove .tmp
  C->>DB: item failed (device_removed)
  C->>DB: run status = aborted
  Note over C: exits 1. Already verified files keep their state.
```

### Archive move fails

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant D as Device
  participant DB as Postgres
  C->>D: rename to ARCHIVE/{recording_id}.mp3
  D-->>C: error
  C->>DB: recording stays verified, recordings.archive_error set, item archive_outcome=archive_failed
  C->>DB: run status = partial
  Note over C,DB: transcription still proceeds. The next plug-in matches the hash, sees archive_error, and retries the move.
```

### Second trigger during a run

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant DB as Postgres
  C->>DB: pg_try_advisory_lock(hashtext(device_id))
  DB-->>C: false
  Note over C: exit 0 with "run in progress" (no-op)
```

### Postgres unavailable

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant DB as Postgres
  participant O as systemd journal + JSONL
  C->>DB: connect
  DB-->>C: connection refused
  C->>O: error log and span
  Note over C: exit 1 with db_error before touching the device
```

If Postgres fails after the run has started, the loop stops, the loop stops and, if the final update succeeds, the run is closed `failed` with `db_error`; if the database is still down, the command exits 1 with `db_error` and the run row stays `running` until the next run marks it `aborted` (`stale_run`). Files finished earlier keep their state.

## Sequence: transcription and tagging

```mermaid
sequenceDiagram
  autonumber
  participant W as worker
  participant DB as Postgres
  participant FS as ./raw-data
  participant M as fluid-speech-pro (sherpa-onnx, CPU, baked into the image)
  participant TX as ./transcriptions
  participant L as LangChain → Claude API
  W->>DB: claim job (kind=transcribe) FOR UPDATE SKIP LOCKED, set lease, start heartbeat
  W->>DB: job done with no work if a current done transcript exists (made by the configured model), or the recording is discarded and already has a done one
  W->>DB: INSERT transcripts(status=running, version=n+1 beside an outdated done row), a stale running one from a dead attempt is failed lease_expired
  W->>FS: read mp3 → decode 16 kHz mono
  W->>M: VAD-split into chunks ≤ STT_CHUNK_MAX_S → transcribe each → offset timestamps
  alt success
    opt an outdated done transcript exists (re-transcription)
      W->>DB: lock the outdated row FOR UPDATE
      W->>TX: copy its .md and .json to _superseded/{recording_id}.vN (never over an existing copy)
    end
    W->>TX: write {recording_id}.md (+front matter) and {recording_id}.json (temporary name, then rename)
    W->>DB: one transaction: job done (StaleClaim aborts here), the outdated row superseded with its reason and _superseded paths, transcripts.status=done, rtf, language null, recordings.duration_s
    W->>DB: INSERT jobs(kind=tag), or re-point the recording's queued tag job to the new transcript
  else decode_error
    W->>DB: transcripts.status=failed(decode_error), job failed (no retry)
  else io_error / transcribe_error
    W->>DB: transcripts.status=failed(error), job requeued with backoff or failed; an outdated done transcript stays done and the original files are put back
  end
  W->>DB: claim job (kind=tag) FOR UPDATE SKIP LOCKED, set lease, start heartbeat
  W->>DB: job done with no work if the recording is discarded
  W->>DB: read the transcript row, the active categories (current versions) and every category name
  alt ANTHROPIC_API_KEY unset or blank
    W->>DB: job failed(auth_error) before any call, no retry
  end
  W->>TX: read {recording_id}.json → transcript text
  W->>L: graph: first TAG_N_CHARS chars + categories (keys C1..Cn) + folder hint (structured output)
  L-->>W: Classification{best_existing, alternatives, new_category?}
  W->>W: validator (schema, keys, confidences, new-category name rules)
  loop while invalid, at most TAG_MAX_REPAIRS repairs
    W->>L: previous output + list of validation errors, ask for a corrected answer
    L-->>W: corrected Classification
    W->>W: validator
  end
  alt valid
    W->>W: map keys to category IDs, then bucket = new | high (≥ TAG_T_HIGH) | low
    W->>DB: one transaction: lock the job claim, if the recording was discarded meanwhile then job done and nothing stored, otherwise get_or_create classifier_version (fingerprint), every earlier pending suggestion of this recording, across its transcripts → superseded (nothing stored, and a tag job queued for the current done transcript, when this transcript was replaced meanwhile), INSERT tag_suggestions(status=pending, best_category_version, repair_attempts, validation_log, tokens, input_sha256, trace_id), job done
  else still invalid after TAG_MAX_REPAIRS repairs
    W->>DB: job failed(invalid_output) with the errors from all attempts, old pending suggestion untouched
  else any other classifier error (400, refusal) or no active category
    W->>DB: job failed(invalid_output) at once, last_error is the exception type and HTTP status only
  else 429 / 5xx / timeout on any call, after LLM_TRANSPORT_RETRIES backoff retries
    W->>DB: job requeued with backoff, then failed(llm_unavailable) at JOB_MAX_ATTEMPTS
  else auth_error (401, 403)
    W->>DB: job failed(auth_error) immediately — no retries
  end
```

## Sequence: review

```mermaid
sequenceDiagram
  autonumber
  actor U as Reviewer
  participant UI as React UI
  participant API as FastAPI
  participant DB as Postgres
  U->>UI: open /review
  UI->>API: GET /api/review/summary
  API-->>UI: {pending: {high:3, low:2, new:1}, flagged: {high:0, low:1, new:0}}
  U->>UI: select "Suggested new" tab
  UI->>API: GET /api/review/items?bucket=new
  API-->>UI: {items, total, next_cursor} (rows with flags, the detail GET /api/review/items/{id} adds the excerpt, alternatives and audio URL)
  U->>UI: play audio, edit proposed name, optionally tick "transcript problem" and add a note, click "Accept new category"
  UI->>API: POST /api/review/items/{id}/decision {action: accept_new, new_category:{...}, transcript_issue, note, expected_status: pending}
  API->>DB: BEGIN, lock the suggestion (FOR UPDATE), check expected_status, lock the recording
  API->>DB: check name not reserved and unique, then INSERT categories(origin=suggested, version=1) + category_versions(v1)
  API->>DB: INSERT reviews(final_category_version=1, method=single, transcript_issue, note), UPDATE tag_suggestions.status=reviewed
  API->>DB: UPDATE recordings(category_id, category_version=1, assigned_review_id, assigned_at), then COMMIT
  API->>API: count vi.review.decisions(action, bucket, method, transcript_issue)
  API-->>UI: 200 {review, final_category, assignment, discarded_at}
  alt suggestion already reviewed
    API-->>UI: 409 Conflict → UI refetches item
  else name reserved or duplicate
    API-->>UI: 422 {field: name, code: reserved_name | duplicate_name} → UI shows inline message
  else action = discard
    API->>DB: INSERT reviews(action=discard, final_category_id=null), UPDATE recordings(discarded_at=now(), category_id=null, category_version=null, assigned_review_id=null), suggestion → reviewed
  end
  UI->>UI: invalidate queries, then next item
```

## User flow

```mermaid
flowchart LR
  P[Plug in recorder] --> N{Auto transfer}
  N -->|ok| S1["Status page: new rows transferred"]
  N -->|error| S2["Status page: run partial/aborted with errors"] --> RT[Fix cause → re-plug or run vi transfer]
  S1 --> W[Wait: transcribe → tag]
  W --> Q[Review page badge shows pending counts]
  Q --> H[High tab: skim, bulk accept]
  Q --> L[Low tab: read excerpt / play audio → accept or change]
  Q --> NC["New tab: accept new category (edit name) or reject → pick existing"]
  Q --> X["Any tab: discard a junk recording"]
  H & L & NC --> DONE["Status: reviewed"]
  X --> DX["Status: discarded"]
  S2 -.-> F[Filter failed → Retry stage]
```
