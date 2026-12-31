# Design: VoiceIntake initial scope (phases 1–3)

## Context

VoiceIntake is a greenfield, single-user, local system. Its input is a Sony IC RECORDER: a vfat USB volume that udisks auto-mounts at
`/run/media/immersinn/IC RECORDER` with `uid=1000`. Recordings are `YYMMDD_HHMM.mp3` files under `REC_FILE/<folder>/`; the current
folders are `FOLDER01`, `RADIO01` and `ThoughtsAndSuch`. `RADIO01` is a factory default folder; it is ignored and the user may delete it.
The user has already created an empty top-level `ARCHIVE/` folder.

The host has no GPU (14 cores, 37 GB RAM), Docker 29.8, Compose v5.2 and Node 22 installed.

Current state:

- 11 mp3s were copied by hand into `raw-data/`. They are also still on the device.
- One transcript, `transcriptions/261109_1647.md`, was produced with **`small.en`** as a quick test; it will be superseded by a Parakeet run.

Inputs: the voice note `transcriptions/261109_1647.md`, the answers in `questions/phase1-3-open-questions.md`,
`questions/round-2-open-questions.md` and `questions/round-3-follow-ups.md`, the plan review of 2026-11-12 (its follow-ups are in
`questions/round-4-review-follow-ups.md`; quality and security gates are in this change's `questions/round-5-quality-gates.md`), and stack research dated 2026-11-10 (versions below were checked on PyPI, npm and Docker Hub that day).
In this change, paths starting with `questions/` are relative to the change's folder (`openspec/changes/add-voiceintake-initial-scope/questions/`).

## Goals / Non-Goals

**Goals:**

- Phases 1 (transfer), 2 (transcription), 3A (automated tagging) and 3B (HITL review), plus a status/admin page.
- Idempotent, restartable, traceable stages. Nothing on the recorder is ever deleted.
- A LangChain-based classifier with a swappable model, with every suggestion tied to a classifier version.
- Telemetry written to local JSONL from day one, with Jaeger available through a Compose profile.
- Everything runs with `docker compose up`.

**Non-Goals:**

- Downstream workflows (turning notes into issues, stories or articles), summarization, search and embeddings.
- Multi-user support, authentication and remote access. The stack binds to localhost only.
- Speaker diarization and translation.
- Mobile UI polish. The UI should work on desktop browsers.
- Benchmarking STT engines against each other (Parakeet vs Whisper). Deferred to a later change; this change only keeps the engine swappable.
- Pruning audio. Everything in `raw-data/` is kept forever.

## Decisions

### D1. Stack and versions (as of 2026-11-10)

| Layer | Choice | Version / image | Why |
| --- | --- | --- | --- |
| Python | CPython **3.14** | `python:3.14-slim-trixie` | Requested. Every dependency below has 3.14 wheels (no blockers found). |
| API | FastAPI + Uvicorn | fastapi 0.162 | Async, typed and auto-generates an OpenAPI spec for the UI client. |
| ORM / migrations | SQLAlchemy 2.1 + Alembic | 2.1.8 / 1.20 | Standard choice. SQLAlchemy 2.1 needs Python 3.11+. |
| DB driver | psycopg 3 (binary) | 3.3.8 | Supports sync and async, and has cp314 wheels. |
| DB | PostgreSQL | `postgres:18` | 18 is the latest GA release (19 is still RC). |
| Job queue | **Postgres-backed queue** (`jobs` table + `FOR UPDATE SKIP LOCKED`) | — | No Redis or Celery needed, and the volume is low. Jobs are visible in SQL and on the status page. |
| LLM | LangChain + LangGraph + `langchain-anthropic` | 1.4 / 1.2.20 / 1.7.10 | Requested. `init_chat_model` makes the provider swappable. The classifier is a LangGraph graph with validation and repair as nodes (D5a). |
| LLM model | **`claude-haiku-5-5`** by default | — | Cheapest model ($0.10 / $0.50 per million tokens) and sufficient for classifying 2,000 characters. Upgrading to `claude-sonnet-5-5` is a config change. |
| STT | NVIDIA **Parakeet-TDT 0.6B v3**, int8 ONNX, via **sherpa-onnx** (Silero VAD for segmentation) | sherpa-onnx 2.0.1 (cp314 wheels) | User's choice. More accurate than Whisper turbo on the Open ASR leaderboard and much faster on CPU, with native word timestamps. See D4. |
| CLI | Typer | — | `vi transfer`, `transcribe`, `tag`, `status`, `backfill`, `archive-map`. Every command has a task and a spec scenario. |
| UI | React 19 + Vite 8 + Tailwind CSS 4 + TanStack Query 5 / Router 1 | Node **26** (Active LTS since 2026-10-28) | A simple SPA in front of FastAPI, so Next.js's server rendering adds nothing. Node 24 and 22 are now in maintenance. |
| UI serving | Static build served by Caddy (or nginx), which proxies `/api` to the API | — | One origin, so no CORS. Vite dev server for development. |
| Telemetry | OTel SDK (traces and metrics are stable; logs are still "development") → OTel Collector (contrib) | collector-contrib 0.165, Jaeger **v2.23** | See D6. `opentelemetry-instrumentation-sqlalchemy` declares `sqlalchemy < 2.1`, so `telemetry.instrument_sqlalchemy` attaches its `EngineTracer` to the engine directly instead of calling the instrumentor (M1). |
| Packaging | `uv` workspace, one `pyproject.toml`, lockfile committed | — | Fast, reproducible builds. |

**Alternatives considered:** Celery with Redis (too heavy for a single user), Next.js (no server rendering needed), SQLite
(PostgreSQL was requested and handles a concurrent worker and API better).

### D2. Service topology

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
    WRK[worker<br/>transcribe + tag loops]
    CLI[cli<br/>one-shot: vi transfer]
    PG[(postgres:18)]
    COL[otel-collector<br/>contrib]
    JG[jaeger v2<br/>profile: tracing]
    MC[(volume: model-cache)]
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
  WRK --> MC
  WRK -- LangChain --> CLAUDE
  API & WRK & CLI -- OTLP/HTTP 4318 --> COL
  COL -- file exporter --> LOGS
  COL -- OTLP --> JG
```

- **api**: REST endpoints. It cannot see the recorder, so it never starts transfers (v1). Serves audio and transcript files read-only. Migrations run in the separate `migrate` one-shot service, which `api` and `worker` depend on.
- **worker**: two loops that claim jobs from the `jobs` table: `transcribe` (`TRANSCRIBE_CONCURRENCY`, default 1, CPU-bound) and `tag`
  (`TAG_CONCURRENCY`, default 2, I/O-bound). Each running job has a heartbeat thread that extends `jobs.lease_until` every
  `JOB_HEARTBEAT_S`; a reaper requeues only jobs whose lease has really expired. The worker also publishes the `vi.review.pending`
  gauge every `METRICS_GAUGE_S`. It is the only service that loads the STT model.
- **cli**: the same image, run one-shot. It is the only service with the device bind mount (D3).
- Images: **`vi-py`** (one image for api, worker and cli, with the STT dependencies; about 1–2 GB) and **`vi-ui`**. Model weights live in the
  `model-cache` volume, not in the image.

### D3. Recorder access: host `.path` trigger → one-shot CLI container

The host runs a **systemd user `.path` unit** with `PathExists=/run/media/immersinn/IC RECORDER` (the mount directory; path escaped with
`systemd-escape`). It starts `voiceintake-transfer.service` (`Type=simple`), which runs
`docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transfer --device "/run/media/immersinn/IC RECORDER" --trigger auto`
(the manual command omits `--trigger`, which defaults to `cli`; this is what fills `transfer_runs.trigger`; `--env-file .env` is
needed because Compose resolves the interpolation `.env` against `deploy/`, not the repo root). Before `vi transfer` the service polls for
`REC_FILE` under the mount (every `TRIGGER_POLL_S`, up to 30 s); if it never appears it logs `REC_FILE not found under <mount> after 30 s;
not a recorder or mount failed` and skips the transfer. Either way it then **waits until the mount directory disappears** (poll every
`TRIGGER_POLL_S`; udisks removes the directory on unmount) before exiting 0.

**Why not `REC_FILE`:** inotify does not see mounts. udisks creates the empty directory `/run/media/<user>/IC RECORDER` first (an event
systemd sees), then mounts the vfat volume onto it; `REC_FILE` appears only through the mount, which raises no inotify event in the
now-watched directory, so a `PathExists=.../REC_FILE` condition is never re-evaluated (UAT M1; round 7 Q1, 2026-11-16).

**Why the wait for unplug:** systemd re-evaluates `PathExists=` every time the triggered service deactivates, and starts it again if the path still
exists. A plain oneshot would therefore loop for as long as the recorder stays plugged in, until the start-rate limit failed the path
unit. Keeping the service active while the device is present suppresses the re-trigger; when the device is unplugged the service exits,
the path unit re-arms, and the next plug-in fires it again. (A user-session unit cannot `BindsTo=` the system-level `.mount` unit that
udisks creates, which would otherwise be the cleaner way to express this.)

The `cli` service:

- bind-mounts `DEVICE_MOUNT_ROOT` (`/run/media/immersinn`) with `bind-propagation: rslave`, using the long `--mount` syntax because the path contains a space;
- runs as `user: "${HOST_UID}:${HOST_GID}"` (1000:1000 here), so renames on vfat succeed;
- mounts `./raw-data` and `./transcriptions` read-write (`vi backfill` imports and moves the existing transcript).

**Why this approach:**

- All transfer logic stays in the Python CLI the user asked for, with a single codebase and a single place for the DB and telemetry.
- Each trigger starts a fresh container, which avoids the stale-mount problem that a long-running container with a device mount has.
- A udev `RUN+=` program would be killed for running too long, and running the CLI natively on the host would split the runtime.

**Alternatives considered:**

- A long-running `transfer` container watching the mount. It is susceptible to stale mounts on unplug.
- A host script that copies to an `inbox/` folder and then calls the API. This is robust but duplicates the copy, verify and archive logic outside Python.
- `udev ENV{SYSTEMD_USER_WANTS}="voiceintake-transfer.service"` on `ID_FS_LABEL=="IC RECORDER"` is the documented fallback if `.path`
  proves flaky. It fires on device add, before udisks has mounted, so the service would first wait for the mount point.

**Pinning:**

- **Device identity:** the volume label `IC RECORDER` plus the presence of `REC_FILE/`. The vfat volume serial (read with `blkid` /
  `lsblk -o UUID` through the mount) is recorded as `device_id`; when it cannot be read, `device_id` falls back to the label.
  The fallback is logged at WARNING and is a decision (ADR-0012, 2026-11-15): inside the `cli` container the serial is usually
  unreadable, so containerised runs use the label as `device_id`. One recorder is in scope; two recorders with the same label
  would share one `device_id` and one advisory lock. Escape hatch, not implemented: pass the serial in from the host unit
  (env var or `--device-id`).
- **Locking:** a Postgres advisory lock keyed on `hashtext(device_id)` enforces one run per device. Because the lock is session-scoped,
  a crashed run releases it automatically; its `transfer_runs` row is left in `running` and is marked `aborted` (`stale_run`) by the
  next run that acquires the lock.

### D4. Transcription engine

The default is the user's choice: **NVIDIA Parakeet-TDT 0.6B v3, int8 ONNX, CPU, through sherpa-onnx**. It sits behind an `SttEngine`
interface (`transcribe(audio) -> Segments`), so another engine can be added later without touching the worker.

- **Why Parakeet:**
  - English WER is about 6.3%, versus about 7.8% for Whisper `large-v3-turbo` on the Open ASR leaderboard.
  - It is reported at about 18–30× realtime on desktop CPUs. This is UNVERIFIED on this host; the first real run records the real-time factor as a metric.
  - It produces native word and segment timestamps.
- **Pipeline:**
  1. PyAV decodes the audio to 16 kHz mono float32. Use the latest PyAV; the faster-whisper/PyAV 19 incompatibility no longer applies.
  2. Silero VAD (bundled with sherpa-onnx) splits it on silence into chunks of at most about 30 s.
  3. Parakeet's offline recognizer transcribes each chunk.
  4. Segment timestamps are offset back to whole-recording time.

  Chunking avoids the model's single-pass length limit and keeps memory flat for 15-minute files.
- **Model files:** the encoder, decoder, joiner and tokens files (about 0.7 GB int8) are downloaded once into the `model-cache` volume. A
  checksum is verified on download. After that, transcription works offline.
- **Licence:** CC-BY-4.0. Add attribution to `NOTICE` and to the transcript front matter (`model: nvidia/parakeet-tdt-0.6b-v3`).
- **Language:** v3 is multilingual (25 European languages), but sherpa-onnx 2.0.1 does not report which language it heard, so
  `language` is stored only when the engine reports one and is null for Parakeet (round 8 Q1). The
  English-only v2 is a config switch away (`STT_MODEL=nvidia/parakeet-tdt-0.6b-v2`, pinned next to v3, ADR-0013), affecting recordings transcribed after the switch (there is no re-transcription in this
  change, round-4 Q3). Comparing them belongs to the deferred benchmark change (`openspec/changes/compare-transcription-models/`).
- **Deferred:** comparing against other models is the separate change `openspec/changes/compare-transcription-models/` (seed brief
  `transcript-model-compare.md`, moved there from this folder). No faster-whisper dependency is added in this change.

### D5. Classifier (LangChain)

```python
llm = init_chat_model(
    settings.LLM_MODEL,
    model_provider=settings.LLM_PROVIDER,  # default anthropic / claude-haiku-5-5
    max_retries=0,
    max_tokens=4096,
)
clf = llm.with_structured_output(Classification, method="json_schema", include_raw=True)
```

- **LangChain only:** the application talks to the model only through LangChain (`init_chat_model`, which returns
  `langchain-anthropic`'s `ChatAnthropic` for the default provider). It never imports or calls the Anthropic SDK; the SDK is an
  indirect dependency of `langchain-anthropic` (and the tests' offline HTTP stub). Provider errors are classified through
  `langchain_core`'s `ModelError` types, which `langchain-anthropic` raises for every SDK error (row 57).
- **Model options:** `max_retries=0`, because the graph owns transport retries; an explicit `max_tokens=4096`, because the model's
  own default makes the SDK demand streaming, and Claude Haiku 5.5 thinks by default, which counts against the cap. The model keeps
  its default effort (row 56).
- Use `method="json_schema"`, which is Anthropic's native structured output, rather than forced tool-calling. Newer Claude models reject a forced `tool_choice`.
- **`Classification` schema:**
  - `best_existing{key, confidence}`, where `key` is an enum of per-request keys (`C1`…`Cn`) built from the active categories;
  - `alternatives[]` of `{key, confidence}`;
  - `new_category?{name, kind, description, rationale}`;
  - `rationale`.
- **Category keys, not slugs or UUIDs:** categories have no slug (the UUID is the identity and the name is editable). For each request
  the prompt lists `C1: Journal (journal) — <description>` and so on. The code keeps the key → (UUID, version) map for that request and
  translates the output back. This keeps prompts short, stops the model inventing identifiers, and stays correct if a name changes between runs.
  Keys follow the categories' UUID order (UUIDv7, so creation order): one fingerprint always gives one key order, which the stored
  category snapshot records, so the input hash can be rebuilt (row 56).
- **Post-validation:** every key must be one sent in the request. `new_category.name` must not match an existing name (case-insensitive,
  active or inactive) and must not be on the reserved catch-all list (`RESERVED_NAMES` in `db/models.py`, D18).
- **Prompt input:** the transcript's first N characters, the active categories with their *current-version* names and descriptions, and the source folder name (for example `ThoughtsAndSuch`) as a weak hint only, never a hard mapping.
- **Versioning:** a classifier version = `sha256(provider, model, prompt_template, n_chars, schema_version, sorted((category_id, category_version) for active categories))`. Look up the row or create it. Editing a category bumps its version, which changes the fingerprint.
- **Input hash:** the suggestion stores `input_sha256`, the sha256 of the rendered messages (system + user) of the *first* model call
  of the classification (not a repair call). It is text-free. It lets an evaluation check that it rebuilt the exact classifier input
  from the stored rows (the classifier version's prompt template, `n_chars` and category snapshot, the recording's folder hint) and the
  transcript file before it re-tags a candidate model's transcript under the same conditions. A test rebuilds the hash that way (round 11 Q3).
- **Category version on outputs:** the suggestion stores `best_category_version`. Editing is always allowed. After an edit, pending
  suggestions for that category with an older version are flagged in the review UI, with a per-item re-tag button and a "re-tag all flagged"
  action. They are never re-tagged automatically, and the reviewer can still decide on them as-is.
- **Telemetry:** `opentelemetry-instrumentation-langchain` (OpenLLMetry, 0.63) emits GenAI spans with tokens and latency. `usage_metadata` is also stored on the suggestion row.
  Content capture is off: the worker forces `TRACELOOP_TRACE_CONTENT=false` for OpenLLMetry and
  `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=metadata_only` for the spans the SDK under `langchain-anthropic` emits, so no prompt,
  transcript or completion text reaches telemetry. A tag job without repairs writes about 20 spans.
- **Validator and self-healing repair loop:** every response passes a deterministic `validate(classification, request_keys, categories)`
  step before anything is stored.
  - **Checks:** schema parse; keys sent in the request; distinct alternatives that differ from the best; confidences in [0,1], with
    alternatives at or below the best; non-empty rationale; new-category name rules (not reserved, not a case-insensitive duplicate,
    1–60 chars, valid kind, non-empty description).
  - **Repair:** on failure, append the model's previous output (as an AI message) and a human message listing each error with the
    valid options, for example "unknown key C7, valid keys are C1–C3", then call again. At most `TAG_MAX_REPAIRS` repairs (default 2),
    so at most `TAG_MAX_REPAIRS + 1` model calls per job, not counting transport retries. Then fail with `invalid_output`.
  - **Records:** `tag_suggestions.repair_attempts` and `validation_log` (the errors from each attempt). For failed jobs, the same log is
    kept in `jobs.last_error`. Spans `tagging.validate` and `tagging.repair` carry the error codes. The metric `vi.tagging.repairs` tracks
    the repair rate. A rising rate signals a prompt or model problem.
  - **Soft check:** a new category proposed while the best confidence is ≥ `TAG_T_HIGH` is logged as a warning, but not repaired.
- **Transport retries (separate budget):** exponential backoff on 429, 5xx and timeouts, at most `LLM_TRANSPORT_RETRIES` (3) per model
  call. They don't count toward repairs. If they're exhausted, the job is requeued under `JOB_MAX_ATTEMPTS` and finally fails with
  `llm_unavailable`. `auth_error` fails the job on the first such response, with no retry. Any other classifier error (a 400, a
  refusal, no active categories to offer) fails the job at once with `invalid_output`; `last_error` holds only the exception type and
  HTTP status. Tokens are counted for failed runs too (row 56).
- **Assignment check:** the worker skips `tag` jobs for recordings that are `discarded`, and marks the transcript's previous `pending`
  suggestion `superseded` in the same transaction that stores the new one. A recording that already has an assignment gets its new
  suggestion flagged "already reviewed" in the queue; the assignment is untouched until the reviewer decides.

#### D5a. Classifier component (LangGraph)

The classifier is a self-contained **LangGraph `StateGraph`** in `voiceintake.tagging`. Validation and repair are built into the
graph, not wrapped around it by the worker. The worker runs the compiled graph for every `tag` job; the CLI (`vi tag`) and the API's
re-tag actions queue those jobs, so all three go through the same component.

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

| Node | Does |
| --- | --- |
| `build_prompt` | Takes the active categories at their current versions (the worker loads them), orders them by UUID, assigns per-request keys `C1…Cn`, builds the system and user messages (first N chars and folder hint), computes the classifier-version fingerprint, and computes `input_sha256` over those first-call messages (before any repair message is appended). |
| `classify` | Calls `init_chat_model(...).with_structured_output(Classification, method="json_schema", include_raw=True)`. Has a LangGraph `RetryPolicy(max_attempts=LLM_TRANSPORT_RETRIES + 1, backoff, retry_on=retryable ModelError / 429 / 5xx / timeout)`, so transport retries never touch the repair budget. `auth_error` is not retried. |
| `validate` | The pure validator. Writes `errors` for this attempt into state and appends them to `validation_log`. |
| `repair` | Appends the previous raw output (AI message) and an error list with valid options (human message), and increments `repair_attempts`. The conditional edge allows at most `TAG_MAX_REPAIRS` (default 2). |
| `finalize` | Maps keys to category UUIDs and versions, computes the bucket, and returns a `ClassificationResult` that carries `input_sha256`. The worker persists it. |
| `fail_invalid_output` | Returns a failed result with the full `validation_log`. |

- **State** (a TypedDict): `transcript_excerpt`, `folder_hint`, `key_map`, `messages`, `raw`, `parsed`, `errors`, `validation_log`,
  `repair_attempts`, `usage`, `classifier_version`, `input_sha256`, `result`.
- **No persistence in the graph:** it doesn't write to the database, so it can be unit-tested with a fake chat model. The worker owns
  transactions and job state. A LangGraph checkpointer isn't needed (each run is short-lived).
- **Extension points:** new nodes, such as a cheap pre-filter, a second-opinion model for the `low` bucket, or a few-shot retriever
  built from reviewed examples, slot in without changing the worker or API.
- **Telemetry:** OpenLLMetry's LangChain instrumentation covers LangGraph runs, so node spans nest under the job's span. `validate` and
  `repair` add their own attributes (error codes, attempt number).

### D6. Observability path (JSONL now → Jaeger)

Every Python process uses the OTel SDK with an **OTLP/HTTP exporter → `otel-collector:4318`**. The collector (contrib build) runs these pipelines:

- `traces`: `file/traces` (JSONL, rotated) and, when enabled, `otlp/jaeger`.
- `metrics`: `file/metrics`.
- `logs`: `file/logs`.

Moving from JSONL to Jaeger is a collector-config change only, enabled with the Compose profile `tracing`: `docker compose --profile tracing up`. No app code changes.
The `otlp/jaeger` exporter stays in the traces pipeline at all times with retries and queueing disabled (M1 implementation note): without
the profile the collector logs one warning per trace batch and the file exporters are unaffected; with the profile the same config reaches
Jaeger. The collector-contrib image has no shell, so it carries no Docker healthcheck; its `health_check` extension on `127.0.0.1:13133`
is probed by the compose smoke test from the host instead.

The `vi-cli` one-shot also works if the collector is down: like every process, it falls back to a local SDK JSONL exporter when `OTEL_EXPORTER_OTLP_ENDPOINT` is unset or unreachable (see below).

- **Jaeger v2:** image `cr.jaegertracing.io/jaegertracing/jaeger:2.23.0`, UI on port 16686. Storage is in memory by default; the
  JSONL files are the durable record. Badger storage can be added later.
- **Collector down:** every Python process also falls back to a local SDK JSONL exporter (`logs/otel/<service>-<pid>.jsonl`) when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is unset or an export fails, so the one-shot CLI never loses its spans. The fallback is not permanent:
  after 60 s the next export tries OTLP again and a success ends the fallback, so a long-lived `api` or `worker` recovers when the
  collector comes back (M1). `api` and `worker` also start after `otel-collector` in Compose.
- **Logs and metrics in a UI:** Jaeger only handles traces. If dashboards for logs and metrics are wanted later, `grafana/otel-lgtm` can replace Jaeger (resolved decision 7).

### D7. Data model (PostgreSQL)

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
    text error_code "stale_run|device_removed|db_error, nullable"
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
    float duration_s
    text origin "device|backfill"
    text status "discovered|verified|archived|failed"
    timestamptz pulled_at
    timestamptz verified_at
    timestamptz archived_at
    text archive_path "ARCHIVE/{id}.ext on device, nullable"
    text archive_error "nullable; set while archive is pending"
    text error_code "verify_mismatch|device_removed|io_error, nullable"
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
    text model_name
    text model_version "model file revision or checksum"
    text md_path
    text json_path
    text language
    float processing_s
    float rtf
    text error_code
    text trace_id
    timestamptz created_at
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
    uuid best_category_id FK
    int best_category_version
    float confidence
    jsonb alternatives
    jsonb proposed_category "nullable"
    text rationale
    text bucket "high|low|new"
    text status "pending|reviewed|superseded"
    int input_tokens
    int output_tokens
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

- Constraints: `UNIQUE(recordings.sha256)`, `UNIQUE(reviews.suggestion_id)`, `UNIQUE(category_versions.category_id, version)`,
  `UNIQUE(lower(categories.name))`, `CHECK (lower(name) NOT IN reserved list)`, partial unique indexes so that at most one `done` and at
  most one `running` transcript exist per recording, `CHECK ((category_id IS NULL) = (category_version IS NULL))` on `recordings`,
  and `CHECK (recording_id IS NOT NULL OR copy_outcome = 'failed')` on `transfer_items`.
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
  | `transcriptions/_superseded/` | `<recording_id>.v<N>.md` / `.json` |

  The original file name and device path live in `recordings.original_name` / `device_path` and in the transcript front matter.
- **Category edits:** run in one transaction. With `expected_version`, update `categories` (`version = version + 1`) and insert a
  `category_versions` row. A version mismatch returns 409. The seed migration inserts version 1 plus its history row for each category.
  Categories have no slug: the UUID never changes and the name is a versioned, editable field.
- **Recording state is derived on two axes**, not stored. The SQL view `v_recording_status` exposes `transfer_state` and
  `pipeline_stage` from the recording, its latest job per kind, latest transcript, latest `pending` suggestion and the assignment.
  Archive can lag transcription, so the two axes are independent. Each axis is evaluated top-down, first match wins:
  - `transfer_state`: `failed` (status `failed`) → `transferring` (status `discovered`) → `archived` (`archive_path` set) →
    `not_on_recorder` (origin `backfill`, `archive_path` null) → `archive_pending` (origin `device`, `archive_path` null, whether or
    not `archive_error` is set yet).
  - `pipeline_stage`: `discarded` (`discarded_at` set) → `failed` (latest job of any kind is `failed`) → `transcribing` / `tagging`
    (a job of that kind is `queued` or `running`) → `tagged` (a `pending` suggestion exists; the UI adds "re-review" when an assignment
    also exists) → `reviewed` (assignment set) → `transcribed` (a `done` transcript) → `transferred`.
  - Discard clears the assignment (`category_id`, `category_version`, `assigned_review_id` → null) in the same transaction. Un-discard
    does not restore it: in one transaction it clears `discarded_at`, sets `undone_at` on the recording's discard reviews not yet undone and
    queues a `tag` job for its `done` transcript, so the recording goes `tagging` → `tagged` and a new pending suggestion returns to
    its queue (row 59).
- Optimistic concurrency for review: a POST includes the suggestion's `status`. A mismatch returns 409.

### D8. State machines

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

`discarded_at` and the category assignment are orthogonal to this machine; they live on the same row but are set only by reviews.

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

`superseded` is not a job state. It is a `tag_suggestions` status set when a re-tag stores a new suggestion, and a `transcripts`
status used only for the backfill import (round-4 Q3).

### D9. Sequence: Phase 1 transfer (happy path)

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
  C->>DB: pg_try_advisory_lock(hashtext(device_id)); mark any stale running run aborted(stale_run); INSERT transfer_runs(running)
  C->>FS: delete leftover raw-data/*.tmp
  C->>D: walk REC_FILE/** (mp3, wav), skipping excluded folders (RADIO01)
  loop each file
    C->>D: read + sha256
    C->>DB: SELECT recordings WHERE sha256=?
    alt no row, or row in failed / stale discovered
      C->>DB: INSERT (or reuse) recordings(id=uuid7(), status=discovered, sha256, original_name, device_path, raw_path)
      C->>FS: copy → .{id}.tmp, fsync, rename to {id}.mp3
      C->>FS: re-hash destination, compare hash + size
      C->>DB: UPDATE recordings(status=verified, pulled_at, verified_at); INSERT jobs(kind=transcribe)
    else row in verified / archived
      C->>DB: transfer_items(copy_outcome=duplicate)
    end
    alt recording.archive_path is null (new, backfilled, or archive pending)
      C->>D: rename → ARCHIVE/{id}.mp3 (flat), sync
      C->>DB: UPDATE recordings(status=archived, archived_at, archive_path, device_path if null, archive_error=null)
    else recording already archived (same content found again)
      C->>D: rename → ARCHIVE/{id}__dupN.mp3, sync
      C->>DB: transfer_items.archive_path only; recording unchanged
    end
  end
  C->>DB: UPDATE transfer_runs(succeeded, counts), then unlock
  C->>FS: rewrite raw-data/manifest.csv
  C-->>O: spans transfer.run > transfer.file > {transfer.hash, transfer.copy, transfer.verify, transfer.archive}
```

### D10. Sequence: Phase 1 error scenarios

In every case below, the source file on the device is left in place or only moved into `ARCHIVE/`. Nothing on the device is deleted.

#### D10a. Hash mismatch after copy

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
  C->>DB: recordings.status = failed (verify_mismatch); row and ID are kept
  Note over D: source untouched; the next run matches the hash to the failed row and retries the copy
```

#### D10b. Device unplugged mid-run

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant D as Device
  participant FS as ./raw-data
  participant DB as Postgres
  C->>D: read file
  D-->>C: EIO or ENOENT
  C->>FS: remove .tmp
  C->>DB: item failed (device_removed)
  C->>DB: run status = aborted
  Note over C: exits non-zero. Already verified files keep their state.
```

#### D10c. Archive move fails (read-only, device full or removed)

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

#### D10d. Second trigger while a run is in progress

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant DB as Postgres
  C->>DB: pg_try_advisory_lock(hashtext(device_id))
  DB-->>C: false
  Note over C: exit 0 with "run in progress" (no-op)
```

#### D10e. Postgres unavailable

```mermaid
sequenceDiagram
  autonumber
  participant C as cli (vi transfer)
  participant DB as Postgres
  participant O as systemd journal + JSONL
  C->>DB: connect
  DB-->>C: connection refused
  C->>O: error log and span
  Note over C: exit non-zero before touching the device
```

### D11. Sequence: Phase 2 transcription and Phase 3A tagging

```mermaid
sequenceDiagram
  autonumber
  participant W as worker
  participant DB as Postgres
  participant FS as ./raw-data
  participant M as Parakeet-TDT v3 (sherpa-onnx, CPU)
  participant TX as ./transcriptions
  participant L as LangChain → Claude API
  W->>DB: claim job (kind=transcribe) FOR UPDATE SKIP LOCKED, set lease; start heartbeat
  W->>DB: job done with no work if a done transcript already exists (no re-transcription in this change)
  W->>DB: INSERT transcripts(status=running, version=n)
  W->>FS: read mp3 → decode 16 kHz mono
  W->>M: VAD-split into chunks ≤ STT_CHUNK_MAX_S → transcribe each → offset timestamps
  alt success
    W->>TX: write {recording_id}.md (+front matter) and {recording_id}.json
    W->>DB: transcripts.status=done, rtf, then job done
    W->>DB: INSERT jobs(kind=tag)
  else decode_error / OOM
    W->>DB: transcripts.status=failed(error), then job failed or requeued
  end
  W->>DB: claim job (kind=tag); skip and mark done if the recording is discarded
  W->>DB: load active categories (current versions) and every category name
  W->>L: first N chars + categories (keys C1..Cn) + folder hint (structured output)
  L-->>W: Classification{best_existing, alternatives, new_category?}
  W->>W: validator (schema, keys, confidences, new-category name rules)
  loop while invalid, at most 2 repairs
    W->>L: previous output + list of validation errors, ask for a corrected answer
    L-->>W: corrected Classification
    W->>W: validator
  end
  alt valid
    W->>W: map keys to category IDs, then bucket = new | high (≥ TAG_T_HIGH) | low
    W->>DB: one transaction: get_or_create classifier_version, previous pending suggestion for this transcript → superseded; INSERT tag_suggestions(status=pending, best_category_version, repair_attempts, validation_log, tokens, input_sha256, trace_id)
  else still invalid after TAG_MAX_REPAIRS repairs
    W->>DB: job failed(invalid_output) with the errors from all attempts; old pending suggestion untouched
  else 429 / 5xx / timeout on any call, after LLM_TRANSPORT_RETRIES backoff retries
    W->>DB: job requeued with backoff, then failed(llm_unavailable) at JOB_MAX_ATTEMPTS
  else auth_error
    W->>DB: job failed(auth_error) immediately — no retries
  end
```

### D12. Sequence: Phase 3B review (user interaction)

```mermaid
sequenceDiagram
  autonumber
  actor U as Reviewer
  participant UI as React UI
  participant API as FastAPI
  participant DB as Postgres
  U->>UI: open /review
  UI->>API: GET /api/review/summary
  API-->>UI: {high:3, low:2, new:1}
  U->>UI: select "Suggested new" tab
  UI->>API: GET /api/review/items?bucket=new
  API-->>UI: items (suggestion, transcript excerpt, audio URL)
  U->>UI: play audio, edit proposed name, click "Accept new category"
  UI->>API: POST /api/review/items/{id}/decision {action: accept_new, new_category:{...}, expected_status: pending}
  API->>DB: BEGIN, then check name not reserved and unique, then INSERT categories(origin=suggested, version=1) + category_versions(v1)
  API->>DB: INSERT reviews(final_category_version=1), UPDATE tag_suggestions.status=reviewed
  API->>DB: UPDATE recordings(category_id, category_version=1, assigned_review_id, assigned_at), then COMMIT
  API-->>UI: 200 {final_category, assignment}
  alt suggestion already reviewed
    API-->>UI: 409 Conflict → UI refetches item
  else name reserved or duplicate
    API-->>UI: 422 {field: name, code: reserved_name | duplicate_name} → UI shows inline message
  else action = discard
    API->>DB: INSERT reviews(action=discard, final_category_id=null); UPDATE recordings(discarded_at=now(), category_id=null, category_version=null, assigned_review_id=null); suggestion → reviewed
  end
  UI->>UI: invalidate queries, then next item
```

### D13. Data flow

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

Error data flow: every failure writes an `error_code` (catalogue in D18) and message to the owning row (`transfer_runs`,
`transfer_items`, `recordings`, `transcripts` or `jobs`), sets the span status to ERROR with `vi.error_code`, increments the matching
counter, and appears on the Status page's failure filter. Nothing is silently dropped, and nothing on the device is removed.

Phase 2 and 3 error paths are the `alt` branches of D11 and D12; each maps to one error code in D18 and one spec scenario:
`decode_error`, `lease_expired`, `model_download_failed`, `transcribe_error` (transcription); `invalid_output`, `llm_unavailable`, `auth_error`
(tagging); 409 `stale_status`, 422 `reserved_name` / `duplicate_name` / `category_inactive` (review and categories).

### D14. API surface (`/api`, JSON; OpenAPI is generated)

| Method & path | Purpose |
| --- | --- |
| `GET /health` | `{db: ok, stt_model_cached: bool, llm_key_configured: bool}`. The API never loads the model; it checks the cache volume (`MODEL_CACHE_DIR` non-empty). HTTP 503 when `db` is not `ok`, so the container healthcheck is meaningful. |
| `GET /transfers?limit=` / `GET /transfers/{id}` | Run history and per-file items (with `copy_outcome`, `archive_outcome`, recording links). |
| `GET /recordings?stage=&transfer_state=&error_code=&folder=&q=` | Status table (backed by `v_recording_status`), paginated. |
| `GET /recordings/{id}` | Detail: both state axes, timeline, suggestions, reviews, assignment, errors, trace IDs. |
| `GET /recordings/{id}/audio` | Stream the mp3 (supports Range requests). |
| `GET /transcripts/{id}` / `GET /transcripts/{id}/markdown` | Transcript metadata and content. |
| `POST /recordings/{id}/retry` `{stage}` (`transcribe` or `tag`) | Re-queue the failed job. Pending archives retry automatically on the next transfer run. |
| `POST /recordings/{id}/undiscard` | Clear `discarded_at`, set `undone_at` on the discard reviews not yet undone and queue a `tag` job for the done transcript (an active one is reused; none while a transcription is active, since it queues its own), in one transaction; the recording returns to stage `tagging` and then to its review queue. The old assignment is not restored. 409 `stale_status` if the recording is not discarded. |
| `GET /stats` | Counts per stage, transfer state, `error_code` and bucket. Same numbers as `vi status`. |
| `GET /review/summary` | Pending counts per bucket, plus flagged counts. |
| `GET /review/items?bucket=&cursor=` (`high`, `low` or `new`) | Queue listing, ordered by `recorded_at` then `pulled_at`, with flags. `cursor` is a keyset over (`recorded_at`, `pulled_at`, suggestion id) of the last item, so paging stays exact while items leave the queue; the response has `items`, `total` and `next_cursor`, and `limit` sets the page size. |
| `GET /review/items/{id}` | Suggestion, exact excerpt (`n_chars` from its classifier version), alternatives, current assignment, audio URL. |
| `POST /review/items/{id}/decision` | `{action, category_id?, new_category?, transcript_issue?, note?, expected_status}`, where `action` is `accept`, `change`, `accept_new`, `reject_new` or `discard`. `transcript_issue` defaults to false and `note` to null; the note is trimmed, an empty or whitespace-only note is stored as null, and one over 500 characters is a 422 `validation_error` on field `note`. The review is stored with `method = single`. On a discarded recording only `discard` is accepted (it clears the item and keeps the original `discarded_at`); any other action returns 409 `stale_status`. |
| `POST /review/items/{id}/retag` | Queue a `tag` job for the item's transcript (an active one is reused, since one recording has at most one active `tag` job); the old suggestion is superseded when the new one is stored. A reused job that was already running may have built its prompt before a category edit; its suggestion then shows the "category edited" flag again, and a second re-tag after it finishes picks up the edit. A discarded recording returns 409 `stale_status`: un-discard it first. |
| `POST /review/retag-flagged` `{bucket?}` | Queue `tag` jobs for every flagged pending item whose recording is not discarded; returns the number queued. |
| `POST /review/bulk-accept` `{ids[]}` | High bucket only, transactional, skips flagged items (category edited, already reviewed) and items whose recording is discarded or whose category is inactive, and reports `skipped`. Each review is stored with `method = bulk` (and `transcript_issue = false`, no note). |
| `GET /categories` / `POST /categories` | List with current version and usage counts; create a human category at v1 (201). Reserved or duplicate names are rejected. |
| `PATCH /categories/{id}` `{name?, description?, kind?, active?, change_note?, expected_version}` | Edit, which bumps the version by 1 and appends a history row. A no-op returns 200 with no new version. A version mismatch returns 409. |
| `GET /categories/{id}/versions` | Full version history, so the UI can compare any two versions. |
| `GET /classifier-versions?limit=` | Version history, newest first, with provider, model, `n_chars`, schema version, fingerprint, prompt template and category snapshot. |
| `GET /config` | Non-secret effective settings: every D18 key except secrets. |

Error bodies share one shape, `{"code": <D18 code>, "message": str, "field": str | null}`; request-validation failures use code
`validation_error` with the offending field. All routes are served under the `/api` prefix (Caddy and the Vite dev proxy forward it unchanged).

**CLI exit codes (M1):** `vi transfer` exits 0 on `succeeded` and on "run in progress", 2 on `partial`, 1 on `failed`, `aborted`, device
not found or database unreachable (`db_error`). The host trigger service logs a non-zero exit and still waits for unplug.

### D15. UI pages

| Route | Page | Main elements |
| --- | --- | --- |
| `/` | **Status (admin)** | Count cards (transferred, archive pending, transcribed, tagging, tagged, reviewed, discarded, failed); filterable recordings table; per-row transfer-state chip and stage chip, error tooltip, Retry button, and links to audio, transcript, review, detail and trace; link to `/transfers`; auto-refresh every `UI_POLL_S` while jobs are active. |
| `/transfers` | **Transfer runs** | Run history table and expandable per-file outcomes with recording links. No "Transfer now" button in v1; instead it shows the `vi transfer` command to copy and the plug-in hint. |
| `/recordings/:id` | **Recording detail** | Original name, device path, archive path; timeline of stages; audio player; rendered transcript; suggestions and review history; current assignment; un-discard; trace links. |
| `/review` | **Review queues** | Tabs High / Low / New with counts; list and detail split view; Accept, Change, Accept-new (editable form), Reject-new and Discard actions (Accept, Change and Discard on one row, row 60), each with an optional "transcript problem" checkbox (with helper text: it is recorded with the decision) and a short note (discard included); "category edited" and "already reviewed" flags with per-item re-tag and "re-tag all flagged"; keyboard shortcuts (`a` accept, `c` change, `d` discard, `j`/`k` navigate), ignored while a text field has focus; bulk accept on High (skips flagged). |
| `/categories` | **Categories** | Table (name, kind, description, version, origin, active, usage count); inline edit form (name, description, kind, optional change note) that saves as a new version; activate or deactivate; reserved and duplicate name validation; "N pending suggestions flagged" notice after an edit; history drawer listing versions with a comparison of any two. |

### D16. User interaction flows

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

### D17. Repository layout

```text
VoiceIntake/
├── .github/
│   └── workflows/
│       └── ci.yml                  # D19
├── pyproject.toml
├── uv.lock
├── NOTICE                          # Parakeet CC-BY-4.0 attribution
├── src/
│   └── voiceintake/
│       ├── config.py
│       ├── cli.py                  # vi transfer | transcribe | tag | status | backfill | archive-map
│       ├── telemetry.py
│       ├── db/
│       │   ├── models.py
│       │   └── migrations/         # Alembic
│       ├── transfer/
│       ├── stt/
│       ├── tagging/
│       ├── api/
│       └── worker/
├── ui/                             # Vite + React + Tailwind
├── deploy/
│   ├── compose.yaml
│   ├── otel-collector.yaml         # Jaeger needs no config file; it is configured in compose.yaml
│   ├── Caddyfile
│   ├── install-host.sh
│   └── host/
│       ├── voiceintake-transfer.path
│       └── voiceintake-transfer.service
├── docs/                           # living architecture docs; see the architecture-docs-sync skill
│   ├── README.md
│   ├── architecture/{conceptual,logical,physical}.md
│   ├── data-model.md
│   ├── interfaces.md
│   ├── runbook.md
│   └── adr/
├── raw-data/                       # bind-mounted; git-kept (.gitkeep), contents ignored
│   └── manifest.csv                # the one tracked data file; rewritten after every transfer run / backfill
├── transcriptions/                 # bind-mounted; git-kept, contents ignored
├── backups/                        # git-kept, contents ignored (used by add-db-backup)
├── logs/
│   └── otel/                       # bind-mounted; git-kept, contents ignored
├── questions/                      # only for questions not yet tied to a change
└── openspec/
    └── changes/<change>/questions/ # this change's answer rounds and uat-m<N>.md gate records
```

### D18. Shared definitions

Every spec uses these names verbatim.

**Config keys (environment, `pydantic-settings`; defaults in `.env.example`)**

| Key | Default | Used by |
| --- | --- | --- |
| `TZ` | host timezone | `recorded_at` parsing, log timestamps |
| `HOST_UID` / `HOST_GID` | `1000` / `1000` | `cli` service user |
| `DEVICE_LABEL` | `IC RECORDER` | transfer |
| `DEVICE_MOUNT_ROOT` | `/run/media/immersinn` | transfer, host trigger |
| `DEVICE_AUDIO_EXTENSIONS` | `mp3,wav` | discovery |
| `DEVICE_EXCLUDE_FOLDERS` | `RADIO01` | discovery |
| `TRIGGER_POLL_S` | `5` | host trigger wait-for-unplug |
| `RAW_DATA_DIR` / `TRANSCRIPTS_DIR` / `LOGS_DIR` | `raw-data` / `transcriptions` / `logs` | all |
| `MODEL_CACHE_DIR` | `model-cache` | worker model download, `GET /health` `stt_model_cached` (added in M1) |
| `JOB_LEASE_S` / `JOB_HEARTBEAT_S` / `JOB_MAX_ATTEMPTS` | `120` / `30` / `3` | job queue |
| `TRANSCRIBE_CONCURRENCY` / `TAG_CONCURRENCY` | `1` / `2` | worker |
| `STT_ENGINE` / `STT_MODEL` | `parakeet` / `nvidia/parakeet-tdt-0.6b-v3` | transcription |
| `STT_THREADS` / `STT_CHUNK_MAX_S` | `8` / `30` | transcription |
| `LLM_PROVIDER` / `LLM_MODEL` | `anthropic` / `claude-haiku-5-5` | tagging |
| `LLM_TRANSPORT_RETRIES` | `3` | tagging |
| `TAG_N_CHARS` / `TAG_T_HIGH` / `TAG_MAX_REPAIRS` | `2000` / `0.80` / `2` | tagging; bounded 1–20000 / 0–1 / 0–10 (and `LLM_TRANSPORT_RETRIES` 0–10), out of range fails at startup (security review F10) |
| `API_ALLOWED_HOSTS` | `127.0.0.1,localhost,api` | API `Host` check (400) and `Origin` check on POST/PUT/PATCH/DELETE (403 `forbidden_origin`); keep in step with the Caddyfile host matcher (security review F1, M4) |
| `REVIEWER_NAME` | `local` | reviews, category edits |
| `VI_ALLOW_FAKES` / `FAKE_FIXTURES` | `false` / none | throwaway stacks only (M4, round 12 Q2): `STT_ENGINE=fake` and `LLM_PROVIDER=fake` select fixture-driven fakes (`stt/fake.py`, `tagging/fake_llm.py`; `FAKE_FIXTURES` is a JSON file keyed by audio sha256, format in the `stt/fake.py` docstring) and are a configuration error unless `VI_ALLOW_FAKES=true`; the worker warns at startup and `GET /health` reports no missing model or key for them |
| `UI_POLL_S` | `5` | status page |
| `METRICS_GAUGE_S` | `30` | worker gauge and the worker's metric export interval (the API and CLI export every 10 s) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` | telemetry |
| `OTEL_FILE_ROTATE_MB` / `OTEL_FILE_KEEP` | `50` / `10` | collector file exporter |
| `JAEGER_URL` | unset | status page trace links |
| `POSTGRES_USER` / `POSTGRES_DB` / `POSTGRES_HOST` | `voiceintake` / `voiceintake` / `postgres` | DB |
| `DATABASE_URL` | `postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${POSTGRES_HOST}:5432/${POSTGRES_DB}` | api, worker, cli, migrate |
| `ANTHROPIC_API_KEY` / `POSTGRES_PASSWORD` | secret | tagging / DB |

Test-harness variables, not application config: `VI_TEST_DATABASE_URL`, `VI_STT_CACHE`, `VI_LIVE_API`, `E2E_BASE_URL`,
`PW_CHANNEL` (runbook, Development environment).

**Status enums**

| Table.column | Values |
| --- | --- |
| `transfer_runs.status` | `running`, `succeeded`, `partial`, `failed`, `aborted` |
| `transfer_items.copy_outcome` | `copied`, `duplicate`, `retried`, `failed` |
| `transfer_items.archive_outcome` | `archived`, `archive_failed`, `not_attempted` |
| `recordings.status` | `discovered`, `verified`, `archived`, `failed` |
| `transcripts.status` | `running`, `done`, `failed`, `superseded` |
| `tag_suggestions.status` | `pending`, `reviewed`, `superseded` |
| `tag_suggestions.bucket` | `high`, `low`, `new` |
| `reviews.action` | `accept`, `change`, `accept_new`, `reject_new`, `discard` |
| `reviews.method` | `single`, `bulk` |
| `jobs.status` | `queued`, `running`, `done`, `failed` |
| `categories.origin` | `seed`, `suggested`, `human` |
| `categories.kind` | `journal`, `article`, `project` |
| `v_recording_status.transfer_state` | `transferring`, `archived`, `archive_pending`, `not_on_recorder`, `failed` (precedence in D7) |
| `v_recording_status.pipeline_stage` | `transferred`, `transcribing`, `transcribed`, `tagging`, `tagged`, `reviewed`, `discarded`, `failed` (precedence in D7) |

**Error codes** (`error_code` columns, `vi.error_code` span attribute, 422 field errors)

| Code | Where | Meaning |
| --- | --- | --- |
| `stale_run` | `transfer_runs` | A `running` run found while acquiring the lock; marked aborted. |
| `device_removed` | `transfer_runs`, `recordings`, `transfer_items` | EIO/ENOENT from the device mid-run. |
| `io_error` | `recordings`, `transfer_items`, `transcripts`, `jobs` | Any other read/write failure; for a `transcribe` job a missing or unreadable raw file, requeued with backoff; for a `tag` job a missing, unreadable or malformed transcript JSON file (only an unreadable one is requeued) or a recording with no `done` transcript. |
| `verify_mismatch` | `recordings` | Destination hash or size differs from the source. |
| `archive_error` | `recordings.archive_error` (message), `transfer_items` | Move into `ARCHIVE/` failed; recording stays `verified`. |
| `db_error` | `transfer_runs`, API | Postgres unreachable at start; in the API, 503 when the database is unreachable and 500 for any other database error (the span records only the exception type). |
| `decode_error` | `transcripts`, `jobs` | Audio could be read but not decoded. |
| `lease_expired` | `transcripts`, `jobs` | Reaper found an expired lease; transcript failed, job requeued. |
| `model_download_failed` | `jobs` | Checksum or download failure for the STT model. |
| `transcribe_error` | `transcripts`, `jobs` | Engine failed with something other than a decode or file-system error; job requeued with backoff (round 8 Q2). An engine that cannot be created defers its jobs instead, attempt given back (row 45). |
| `invalid_output` | `jobs` | Classifier output still invalid after `TAG_MAX_REPAIRS`, or any other classifier error (a 400, a refusal, no active categories), failed at once. |
| `llm_unavailable` | `jobs` | Transport retries and job attempts exhausted. |
| `auth_error` | `jobs` | Claude API key missing or rejected. |
| `unknown_key`, `duplicate_alternative`, `confidence_range`, `confidence_order`, `empty_rationale`, `reserved_name`, `duplicate_name`, `invalid_kind`, `empty_description`, `name_too_long`, `schema_error` | `validation_log` entries | Validator error codes (D5). |
| `stale_status` (409), `stale_version` (409), `reserved_name` (422), `duplicate_name` (422), `category_inactive` (422), `validation_error` (422), `not_found` (404) | API | Error model. |

**Metrics**

| Name | Kind | Attributes |
| --- | --- | --- |
| `vi.transfer.files` | counter | `outcome` (= `copy_outcome`) |
| `vi.transfer.failures` | counter | `error_code` |
| `vi.stt.rtf` | histogram, bucket bounds 0.05 to 2.0 | `stt.model` |
| `vi.stt.audio_seconds` | counter | `stt.model` |
| `vi.tagging.latency_ms` | histogram | `llm.model` |
| `vi.tagging.tokens` | counter | `direction` (`input`/`output`), `llm.model` |
| `vi.tagging.repairs` | counter | `error_code` |
| `vi.jobs.failed` | counter | `kind`, `error_code` |
| `vi.review.pending` | observable gauge | `bucket` |
| `vi.review.decisions` | counter | `action`, `bucket`, `method` (`single`/`bulk`), `transcript_issue` (`true`/`false`). No text and no ids; the review note never reaches telemetry. |

**Spans and attributes**

`transfer.run` > `transfer.file` > `transfer.hash` / `transfer.copy` / `transfer.verify` / `transfer.archive`; `transcribe.job` >
`stt.decode` / `stt.vad` / `stt.recognize`; `tag.job` > LangChain/LangGraph spans, `tagging.validate`, `tagging.repair`; FastAPI
request spans. Attributes: `vi.recording_id`, `vi.transcript_id`, `vi.job_id`, `vi.classifier_version`, `vi.error_code`,
`stt.model`, `stt.audio_seconds`, `llm.model`. Service names: `vi-api`, `vi-worker`, `vi-cli`.

### D19. Continuous integration and milestone gates

Each milestone in `tasks.md` ships its own UI and ends with a gate (round-4 Q5): CI green, the `docs/` sync checklist from the
`architecture-docs-sync` skill, a UAT checklist the user runs on real data, and feedback recorded in `questions/uat-m<N>.md` before
the next milestone starts. `docs/` is the current-state architecture documentation (conceptual, logical, physical, data model,
interfaces, ADRs, runbook); OpenSpec changes are the deltas. It is created in milestone 0 from this design and kept in sync by the
skill at the end of every implementation session. Milestone 0 ("Phase 0") sets up the
repository, toolchain and CI skeleton so every later milestone only adds jobs.

`.github/workflows/ci.yml` (build and test jobs) and `.github/workflows/security.yml` (the four security jobs, which also run on
the weekly schedule) run on push and pull request:

| Job | Does | Added in |
| --- | --- | --- |
| `workflows-lint` | actionlint (pinned image) over `.github/workflows`, shellcheck on `run:` steps, then `deploy/ci-consistency.py` (pinned versions agree across files; required checks equal the job ids); same two steps in `make workflows`, part of `make check` | M0 |
| `py-lint` | `ruff check`, `ruff format --check`, `pyright` | M0 |
| `py-test` | `pytest` with a `postgres:18` service container; coverage uploaded as an artifact | M0 (placeholder), grows each milestone |
| `ui-lint` / `ui-test` / `ui-build` | eslint, Vitest, `vite build` | M0 |
| `docker-build` | builds `vi-py` and `vi-ui` (no push) | M0 |
| `secrets` | gitleaks (pinned binary, checksum verified) over the full history | M0 |
| `semgrep` | `p/python`, `p/typescript`, `p/react`, `p/owasp-top-ten`; `--metrics=off`; fails on `ERROR` | M0 |
| `trivy-fs` | vulnerabilities in `uv.lock` and `package-lock.json`, misconfigurations in Dockerfiles and `deploy/compose.yaml`; `HIGH,CRITICAL`, exit 1 | M0 |
| `trivy-image` | both built images, vulnerabilities only with `--ignore-unfixed` (round 6 Q1 c: unfixed base-image CVEs are not actionable; Trivy's secret scanner misfires on vendored source, gitleaks owns secrets); the Python image runs `apt-get upgrade` and drops pip | M0 |
| `trivy-image` report steps | weekly and on `workflow_dispatch`: the findings hidden by `--ignore-unfixed`, per image, in the job summary; `exit-code 0`, cannot fail the check | M0 |
| weekly schedule | the four security jobs re-run Tuesday 06:00 UTC and open an issue on new findings | M0 |
| `coverage` | part of `py-test`: `diff-cover` fails below 95 % on changed lines (M0); total on `src/voiceintake` must stay ≥ 85 % and may not drop more than 0.5 points below the last green run (ratchet, from M1) | M0 / M1 |
| `compose-smoke` | `docker compose up -d`, wait for health, `GET /health`; from M4 always as the throwaway project `voiceintake-smoke`, never with `.env` | M1 |
| `e2e` | `make test-e2e` (the in-process fake-device / fake-LLM / fake-STT script, `tests/e2e/`); then `make fresh-run` (task 10.2, row 63): the throwaway project `voiceintake-fresh` (+40000) built from scratch, the committed fixture recording backfilled and then transferred again with a second file from the fake recorder (one duplicate archived, one copy), transcribed by the real model from `actions/cache` and tagged by the fake LLM, a second transfer with zero copies, and `make test-live` and the Playwright `make e2e` run against it (round 10 Q3); then `make walkthrough` on its own throwaway project (task 10.6); required on every PR, also `workflow_dispatch` | M4 |
| licence check | `make license-check` in `ui-lint` (and in `make check`): Trivy's licence scanner over the runtime and dev Python environments and `ui/node_modules` against `security/licenses.toml`; `make license-check-image` in `make pre-pr` (task 10.7) | M4 |
| `stt-real` / `llm-live` | one real Parakeet run (`make test-slow`); one live Haiku call through the worker's classifier (`make test-llm`, pytest marker `llm`, `.github/workflows/llm-live.yml`, `ANTHROPIC_API_KEY` repository secret; `make test-llm` fails without the key instead of skipping) | M2 / M3, `workflow_dispatch` only (dispatchable once the file is on `main`) |

The real recorder is never exercised in CI, and the real model only from `actions/cache` (keyed on the pinned sha256, filled on
a cache miss) in `stt-real` and, from M4, `e2e`. Up to M3, the recorder, the first download into the `model-cache` volume and the
user's own recordings were part of each gate's UAT checklist. From M4 the gate's end-to-end run is a fresh throwaway stack with
the committed audio on a fake recorder (`make fresh-run`, row 63), the same run as the CI `e2e` job.

**Throwaway stacks (M4, round 12 Q3).** Every test stack (CI `e2e`, `compose-smoke`, the walkthrough, a local UAT stack) runs
through `deploy/throwaway-stack.sh` as its own Compose project: the name `voiceintake` is refused, published ports move by an
offset (default 10000), images are tagged per project, and the generated `.env`, data folders and a fake recorder live under the
git-ignored `.throwaway/<project>/`; `down` removes only that project's volumes, images and folder. `deploy/compose.yaml` takes
`VI_DATA_ROOT`, `VI_ENV_FILE`, `VI_MODEL_CACHE`, `VI_IMAGE_PY`/`VI_IMAGE_UI` and `VI_PORT_*`, whose defaults render the live stack
unchanged; `deploy/compose.throwaway.yaml` mounts a fixtures folder read-only at `/app/fixtures`. The live suite follows a
throwaway stack through `VI_LIVE_*` variables (`eval "$(deploy/throwaway-stack.sh env)"`).

**Merge policy (round 5, defaults until answered):**

- Blocking: any leaked secret; any **critical or high** vulnerability with a fix available; any Semgrep `ERROR` finding; changed-line
  coverage below 95 %, or total coverage below 85 % or lowered by more than 0.5 points (round 5 Q5); any lint, type or test failure.
  `# pragma: no cover` needs a reason and is reviewed at each gate. Medium and low findings are reported in the job summary only.
- Accepted findings live in the tool's own ignore file, each with a reason and an expiry of at most 30 days: `.trivyignore.yaml`
  (`expired_at`, after which Trivy reports the finding again), `.semgrepignore` or a `nosemgrep: <rule> -- <reason>` comment, ruff
  `# noqa: S### -- <reason>`. `security/README.md` indexes them. "Localhost only, single user" is an acceptable reason but never
  an automatic downgrade.
- Tools, one per job: gitleaks (secrets), ruff `S` rules (fast Python SAST), Semgrep (cross-language SAST), Trivy (dependency, config
  and image vulnerabilities), pyright `standard`, pytest-cov. Bandit, pip-audit and npm audit are not used: ruff and Trivy cover them.
  `make check` runs the local subset (everything but Semgrep and the image scan) and is what the agent runs before opening a pull
  request (AGENTS.md). At a phase gate the agent runs `make pre-pr`, which adds the image builds and the image scan.
- Dependency updates: Renovate (Mend app) with grouped weekly PRs (LangChain, FastAPI core, OpenTelemetry, React/UI, tooling) and
  lock-file maintenance; auto-merge for patches everywhere and minors of dev-only dependencies when CI is green; runtime minors and
  all majors are reviewed. Renovate commits use `chore(deps):`.
- Code scanning: no SARIF upload while the repository is private (GitHub code scanning is paid for private repos); findings go to
  job summaries, artifacts and the weekly issue. Switch to SARIF upload if the repo goes public.
- Branching (round 6): one integration branch per change, `spec/<change>`, cut from `main`; one branch per phase,
  `phase/<change>/<N>`, merged into the spec branch by pull request when the phase gate passes; one pull request from the spec
  branch into `main` when every task is done. `main` and `spec/*` are protected alike (PR and green CI required, self-approval
  allowed, admin bypass only with a stated reason). Renovate reads its config from `main` only, so pointing it at the spec branch
  needs a one-line `baseBranches` change on `main` (user decision, see round 6 Q3). Commits follow
  conventional commits with package-name scopes, enforced by a `commit-msg` hook.
- Milestone 4 ends with a written security review (`docs/security.md`) in addition to the scanners.

## Risks / Trade-offs

- [Parakeet's CPU speed and accuracy figures are third-party and unverified on this host] → Record the real-time factor and duration per transcript from the first run. The engine interface keeps a later switch cheap, and the benchmark change is already planned.
- [Parakeet v3 is multilingual and does not report the language it heard, so a short or noisy clip could be transcribed as another language unnoticed] → Spot-check transcripts at UAT. If it happens, switch to the English-only v2 through config (round 8 Q1).
- [VAD chunking can split mid-word or drop very quiet speech] → Use chunks of at most about 30 s with a small overlap or padding. Spot-check the transcripts; the systematic comparison with `small.en` and other engines is the change `compare-transcription-models` (row 47). `parakeet.limit_chunks` enforces the 30 s bound after VAD.
- [Python 3.14 is new, so some wheels are young] → Lock versions with `uv.lock`. If a wheel regresses, fall back to the `python:3.13` base image (a one-line change) and to the `uuid6` package for `uuid7()`, which the stdlib only has from 3.14.
- [ID-named files (device archive, `raw-data/`, `transcriptions/`): browsing folders no longer shows original names] → The DB is the source of truth (`original_name`, `device_path`, `archive_path`), and transcript front matter repeats the original name and date. The Recording detail page shows both, and a `vi archive-map` CLI command can print or export the mapping.
- [Device bind mount (`rslave`) depends on host mount propagation being shared] → One-shot containers avoid stale mounts. The install script verifies propagation. Fallback: a host-side copy to `inbox/`.
- [systemd `PathExists=` re-fires while the path still exists] → The trigger service waits for the mount directory to disappear (unplug) before exiting (D3). Task 4.8 tests "no re-fire for an hour while plugged in". Fallback: the udev `SYSTEMD_USER_WANTS` rule.
- [The database is the only map from ID-named files back to original names] → `raw-data/manifest.csv` is rewritten after every run and backfill, transcript front matter repeats the original name, and the README documents `pg_dump`. Scheduled backups are round-4 Q2.
- [Transcription of a long file could outlive the job lease] → Heartbeat extends the lease; the reaper fails the stale `running` transcript before requeueing, and a partial unique index forbids two `running` transcripts per recording.
- [vfat quirks: 2-second mtime resolution, no chown, case-insensitive names] → Identify files by hash, not mtime. Run as uid 1000. Compare names case-insensitively for collisions.
- [Note text is sent to the Anthropic API (only the first N characters)] → This is documented. The provider can be swapped for a local model through config, and N limits exposure.
- [LLM proposes many near-duplicate new categories] → Include existing names and descriptions in the prompt; reject case-insensitive duplicate names; show similar existing categories in the New tab; a human gates every new category.
- [Jaeger with in-memory storage loses traces on restart] → JSONL is the durable record. Add Badger storage later if needed.
- [The OTel logs SDK is still in "development"] → Pin versions. Logs also go to stdout as structured JSON.
- [The API container cannot see the recorder] → In v1 transfers and archive retries only run through the host trigger or the CLI. The UI shows the command. A host-side helper for a "Transfer now" button can come in a later change.

## Migration Plan

1. Bring up the stack. Migrations create the schema and seed Journal, Article and VoiceIntake (kind `project`) at version 1.
2. Run `vi backfill raw-data/` to register the 11 existing mp3s (`origin=backfill`, `status=verified`), rename each in place to
   `raw-data/<recording_id>.mp3` (original name recorded), and queue transcription.
   The existing `transcriptions/261109_1647.md` (`small.en`) is imported as transcript v1 and moved to
   `transcriptions/_superseded/<recording_id>.v1.md`. The Parakeet run then writes `transcriptions/<recording_id>.md`.
3. Plug in the recorder. The same 11 files hash-match, so they are archived on the device only and not re-copied; their `device_path`
   and `archive_path` are filled in at that point.
4. **Rollback:** stop the stack. Files in `raw-data/` and `transcriptions/` remain plain files. Files on the device are only ever moved
   into `ARCHIVE/`. `raw-data/manifest.csv` (and `vi archive-map --csv` while the DB is up) maps ID → original name and path, so both the
   device and `raw-data/` can be restored to their original names.

## Resolved decisions (rounds 2–13 in `questions/`, `phase-2-gaps.md`, `phase-2-uat-remediation-plan.md`)

| # | Topic | Decision |
| --- | --- | --- |
| 1 | STT model | Parakeet-TDT 0.6B v3 is the default. Benchmarking is deferred to a later change. |
| 2 | "Transfer now" in the UI | No button in v1 (default). Transfers start on plug-in or from the CLI; the UI shows the CLI command. |
| 3 | Device folder | Passed to the classifier as a hint only (default). |
| 4 | `RADIO01` | Ignored, via a configurable exclusion list. The user may delete the folder. |
| 5 | Categories | The seed descriptions are accepted. Definitions live in PostgreSQL. A Categories page views and edits them; each edit adds 1 to the version; suggestions and reviews store the category version. |
| 6 | Archive layout | Flat `ARCHIVE/<recording_id>.<ext>`; the original device path is stored in the DB. |
| 7 | Observability | JSONL from day one; Jaeger behind the `tracing` profile; revisit `grafana/otel-lgtm` later (default). |
| 8 | Stack | Confirmed: Node 26, Python 3.14, `claude-haiku-5-5`, React 19 / Vite 8 / Tailwind 4, PostgreSQL 18 with an in-Postgres queue. |
| 9 | Retention | Keep forever (default). |
| 10 | Archive file name (round 3) | Pure ID: `ARCHIVE/<recording_id>.<ext>` (default). |
| 11 | `raw-data/` naming (round 3) | Also ID-named, `raw-data/<recording_id>.<ext>`, to avoid ambiguity between same-named files. Transcripts follow: `transcriptions/<recording_id>.md`. |
| 12 | Category slug (round 3) | Dropped. The UUID is the permanent identity and `name` is the editable, human-readable label. The LLM sees per-request keys (`C1`…). |
| 13 | Version bumps (round 3) | Any change to name, description, kind or active flag adds 1. |
| 14 | Edits vs pending suggestions (round 3) | Edits are always allowed. Pending suggestions whose *best* category was edited are flagged with re-tag options and never re-tagged automatically. |
| 15 | Discard action (round 4 Q1, default accepted) | A `discard` review action marks junk recordings `discarded`, with un-discard on the detail page. |
| 16 | Name-mapping safety (round 4 Q2) | `raw-data/manifest.csv` after every run and backfill; `pg_dump` documented. Scheduled backups are the separate change `add-db-backup`. |
| 17 | Re-transcription (round 4 Q3) | None in this change: a recording with a `done` transcript is never transcribed again. Failed transcriptions can be retried. The only superseded transcript is the backfill import. |
| 18 | Extrapolations (round 4 Q4) | ID-named transcripts, no slug, sherpa-onnx, `.wav` discovery, PyAV unpinned: kept. The user confirmed that transcription runs inside the worker container, isolated from the host. |
| 19 | Change structure (round 4 Q5) | One change; milestones 0–4, each with its own UI and a gate (CI green, UAT on real data, feedback in `questions/uat-m<N>.md`); a GitHub Actions workflow built up per milestone (D19). |
| 20 | Recorder clock timezone (round 4 Q6) | `TZ` from `.env`, default `America/Denver` (the host's zone); unparseable names get `recorded_at = null`. |
| 21 | Host trigger (review fix) | systemd user `.path` + a service that waits for unplug, to avoid the `PathExists=` re-trigger loop. udev is the fallback. |
| 22 | Assumptions carried from the first draft | `vi backfill` renames the 11 files in place; seed names Journal, Article, VoiceIntake; the UI shows project categories as "project · VoiceIntake". |
| 23 | Merge-blocking policy (round 5 Q1) | Block on secrets, critical/high with a fix, Semgrep `ERROR`; tool-native ignore files with 30-day expiry for the rest; medium/low report-only. |
| 24 | Security tooling (round 5 Q2) | gitleaks, ruff `S` rules, Semgrep, Trivy (fs + image), pyright `standard`. No Bandit, pip-audit or npm audit. |
| 25 | Dependency updates (round 5 Q3) | Renovate with grouped weekly PRs; auto-merge patches and dev-only minors; runtime minors and majors reviewed. |
| 26 | Scheduled scans and code scanning (round 5 Q4) | Weekly Tuesday run of the security jobs; no SARIF upload while the repo is private. |
| 27 | Coverage (round 5 Q5) | 95 % on changed lines per PR from M0; total floor 85 % on `src/voiceintake` from gate M1, ratcheting (max 0.5-point drop); `no cover` pragmas need a reason; none for the UI. |
| 28 | PR granularity and branch protection (round 5 Q6, amended round 6) | One PR per phase into the change's `spec/<change>` branch, one PR per change into `main`; `main` and `spec/*` protected with self-approval allowed; Renovate auto-merge under the same rule. |
| 29 | Commit convention (round 5 Q7) | Conventional commits with package scopes, `commit-msg` hook. |
| 30 | Localhost posture (round 5 Q8) | No automatic severity downgrade; ignore-file entries only. |
| 31 | Final security review (round 5 Q9) | `security-review` skill pass plus `docs/security.md` in milestone 4. |
| 32 | Image scan scope (round 6 Q1) | `trivy-image` scans vulnerabilities only with `--ignore-unfixed`, the single documented exception to D30 and limited to images; `trivy fs` stays strict; weekly report steps in `trivy-image` keep the hidden list visible. |
| 33 | Development environment (M0 bootstrap) | One long-lived dev container per repository (`.devcontainer/`), rebuilt when the toolchain changes, not per milestone. CI and the images are the reference; `.python-version` and `.node-version` pin host fallbacks. |
| 34 | Branch protection on a private repo (round 6 Q2) | Server-side protection via `protect-main.sh` for `main` and the spec branch as soon as GitHub recognises Pro on the owner account (2026-11-14: HTTP 403; 2026-11-15: applied to both branches after the account upgrade); the pre-push hook stays as the local guard. |
| 35 | Branching model (round 6, user direction 2026-11-14) | `main` ← `spec/<change>` ← `phase/<change>/<N>`. Phase 0 had already been merged to `main` under the earlier rule and stays there. |
| 36 | Host trigger mechanism (round 7 Q1, 2026-11-16) | The `.path` unit watches the mount directory, not `REC_FILE` (inotify does not see mounts); the service waits up to 30 s for `REC_FILE`, then runs `vi transfer`, and waits for the directory to disappear before exiting. udev stays the fallback. |
| 37 | Jaeger shows only live spans (round 7 Q2, 2026-11-16) | ADR-0011 stands: no queue or retry on `otlp/jaeger`; runs made while Jaeger is down are in `traces.jsonl` only. Docs say to start `--profile tracing` before the runs to inspect. Replay from the JSONL files via the collector's `otlpjsonfile` receiver is a noted option, not implemented. |
| 38 | `raw-data/manifest.csv` stays tracked (round 7 Q3, 2026-11-16) | Committed after a backfill or transfer changes it (`chore(data): …`); the audio next to it stays ignored (ADR-0003). |
| 39 | Phase 2 review remediation (`phase-2-gaps.md`, 2026-11-16) | v2 pinned next to v3 so "Engine switched" can happen (G1); a missing or unreadable raw file is `io_error`, retried (G2); VAD chunks longer than `STT_CHUNK_MAX_S` are split before recognition (G4); files of a failed commit are removed (G5); API retry refuses a recording with a `done` transcript (G6); panel shows recorded-at and the failure message (G7); `JOB_HEARTBEAT_S < JOB_LEASE_S` enforced (G9). G3 and G8 are round 9 defaults. |
| 40 | Language when the engine reports none (round 8 Q1, 2026-11-18) | Stored only when the engine reports one; null for Parakeet via sherpa-onnx, shown as a dash. |
| 41 | Generic transcription failure code (round 8 Q2, 2026-11-18) | `transcribe_error`, requeued with backoff up to `JOB_MAX_ATTEMPTS` (D18). |
| 42 | `vi transcribe --pending` and failed recordings (round 8 Q3, 2026-11-18) | The sweep queues only recordings with no `transcribe` job and reports the failed ones it skipped; retry is one explicit command or the Retry button per recording. |
| 43 | Gate M2 UAT scope (round 8 Q4, 2026-11-18) | Every recording registered at gate time (15 at M1, 17 on 2026-11-18 after two new transfers), not a fixed count. |
| 44 | `tag` chain between M2 and M3 (round 8 Q5, 2026-11-18) | Each finished transcript queues its `tag` job now; transcribed recordings read `tagging` until M3 runs them. |
| 45 | Engine configuration error (round 9 Q1 default, 2026-11-18) | Jobs keep being deferred with `transcribe_error` and their attempt given back, so a fixed `.env` and a worker restart resume them; a deferral is not counted in `vi.jobs.failed`. |
| 46 | `tagging` count card (round 9 Q2 default, 2026-11-18) | The status page shows a `tagging` card after `transcribed` (D15). |
| 47 | UAT feedback for gate M2 (`phase-2-uat-remediation-plan.md`, 2026-11-18) | The quality comparison against `small.en` leaves gate M2 for `compare-transcription-models`; the remaining UAT checks are automated: a read-only live-stack suite (`make test-live`), a Playwright detail-page test (`make e2e`), and worker tests on a committed real recording (restart mid-job, failure and Retry). Health-check requests are no longer traced (row 49). Gate M2 passed 2026-11-19. |
| 48 | Where `compare-transcription-models` lives (round 10 Q1, 2026-11-19) | On its own branch `spec/compare-transcription-models` from `main`, worked by a separate session. This change carries only the D4 pointer and never commits that folder. |
| 49 | Health checks in the traces (round 10 Q2, 2026-11-19) | `GET /api/health` and its probe query are not traced and produce no HTTP metrics. A failed check is not logged yet: it shows as a 503 with `db: error`, uvicorn's access line in `docker compose logs api` and an `unhealthy` container. A WARNING log for it is task 7.9 (M3), not phase 2. Done in phase 3: a failed check logs one WARNING with the exception type only (never the driver message, which can carry the connection string), and it reaches `logs/otel/logs.jsonl`. |
| 50 | Where the live-stack and Playwright checks run (round 10 Q3, 2026-11-19) | On demand against the live stack at each gate, with the results recorded in the gate's plan or UAT file. From M4 the `e2e` CI job also runs both against a stack seeded with the committed fixture recording, as a required check (Q3 (b) and (c); D19, task 10.1). |
| 51 | The unused contrib FastAPI instrumentor (round 10 Q4, 2026-11-19) | Removed with its dependency in the first PR of phase 3 (task 7.9); FastAPI's built-in telemetry stays. Checked 2026-11-19: its spans and `http.server.*` metrics use the stable OTel HTTP names (`phase-2-uat-remediation-plan.md` section 6), and task 7.9 pins them in a test against the real app. Done in phase 3: the dependency (with `opentelemetry-instrumentation-asgi` and `asgiref`) is gone, and a test runs the real app in a fresh process and pins its spans and metrics. |
| 52 | How a review was made (round 11 Q1 (a), 2026-11-19) | `reviews.method` (`single` or `bulk`); a bulk accept writes `bulk`, every other decision `single`, so an evaluation can weight or leave out bulk accepts (D7, D14, task 7.10). |
| 53 | Transcript problem flag and note (round 11 Q2 (a), 2026-11-19) | Every review decision, discard included, takes an optional "transcript problem" checkbox and a short note: `reviews.transcript_issue` (boolean, default false) and `reviews.note` (text, nullable; trimmed, blank stored as null, at most 500 characters). The note stays in the database and never goes into logs, spans or metrics (D7, D14, D15, tasks 7.10, 8.1, 9.1). |
| 54 | Classifier input hash (round 11 Q3 (a), 2026-11-19) | `tag_suggestions.input_sha256`: the sha256 of the rendered messages (system + user) of the first model call. It is text-free, and a test rebuilds it from the stored rows and the transcript file (D5, tasks 7.6, 7.8, 7.10). |
| 55 | Review decisions in telemetry (round 11 Q4 (a), 2026-11-19) | Counter `vi.review.decisions` with attributes `action`, `bucket`, `method` and `transcript_issue`; no text and no ids (D18, task 8.1). |
| 56 | Phase 3 implementation choices (confirmed by the user 2026-11-19) | The model keeps its default effort (the user chose that over `effort="low"`), with `max_retries=0` and `max_tokens=4096` (D5). Category keys follow UUID order (D5). A classifier error other than transport, auth or invalid output fails the job at once with `invalid_output`, and tokens are counted for failed runs (D5, D18). LLM span content capture is off (D5). `METRICS_GAUGE_S` is also the worker's metric export interval (D18). A discarded recording accepts only `discard` and cannot be re-tagged; bulk accept also skips discarded recordings and inactive categories; the review queue pages by keyset (D14). |
| 57 | LangChain only (user, 2026-11-19) | The application reaches the model only through LangChain and `langchain-anthropic`, never the Anthropic SDK directly; errors are classified through `langchain_core`'s `ModelError` types. `anthropic` is a dev-only dependency for the tests' offline HTTP stub (D5). |
| 58 | Reserved category names (user, 2026-11-20) | The catch-all names (`other`, `misc`, `miscellaneous`, `uncategorized`, `uncategorised`, `general`, `unknown`, `none`) are a code constant, `RESERVED_NAMES` in `db/models.py`, not a config key: the CHECK constraint of migration 0001 already used it, so a configurable list could only disagree with the database. `CATEGORY_RESERVED_NAMES` is gone from `Settings`, `.env.example` and D18; a leftover line in `.env` is ignored. |
| 59 | Un-discard returns the recording to review (UAT M3 step 4, user, 2026-11-20) | UAT found un-discarded recordings stuck at `transcribed`: no pending suggestion, no tag job, and the discard review still read as the standing decision. Un-discard now queues a re-tag in the same transaction (one model call; reusing the old suggestion is not possible, a reviewed suggestion cannot take a second review) and marks the discard review `undone_at` (migration 0006, which also backfills `undone_at` on discard reviews of recordings that are no longer discarded, with the migration's own time: the real un-discard time was never stored; on a recording discarded again, the discard reviews older than its `discarded_at`, which the first discard of a cycle sets to its own `reviewed_at`). The tag worker reads the recording `FOR SHARE`, so a tag job that finds it discarded cannot finish after an un-discard has reused it. The detail page shows such a review as undone, and the timeline shows the un-discard. The old assignment is still not restored (round 4 Q1). Task 9.6. |
| 60 | Review decision panel (UAT M3, user, 2026-11-21) | Accept, Change (picker and button) and Discard sit on one action row. The "transcript problem" checkbox gets helper text saying it is recorded with the decision and naming the actions; the user chose that over disabling Accept while it is ticked, so the flag still goes with any action (round 11, rows 52–55). Task 9.7. |
| 61 | UAT walkthrough library (UAT M3, user, 2026-11-21) | The human UAT steps become Playwright specs on a throwaway Compose project seeded with synthetic fixtures (fake STT and fake LLM), in M4 next to the `e2e` job (task 10.6) rather than before gate M3. Fixtures are synthetic, modelled on the real data's shape: real transcripts in the repository would be published. |
| 62 | Copyleft licence (user, 2026-11-21) | The project gets a viral copyleft licence in M4: AGPL-3.0-or-later by default (it also covers serving the app over a network), with a dependency licence-compatibility check. Task 10.7. |
| 63 | M4 end-to-end run on a fresh stack (round 12 Q1 and Q2, user, 2026-11-22) | Task 10.2 no longer uses the recorder or the live stack. It runs on a throwaway stack built from scratch (empty database, migrations from zero) with the committed test audio on a fake recorder, the real Parakeet STT and the fake LLM (no Anthropic calls). The run covers backfill, a duplicate transfer (archived on the device, `device_path` filled in, no re-copy), a new copy, every recording `done` and tagged, the run's trace, a second transfer with zero copies, then `make test-live` and `make e2e` against it. One script, `make fresh-run`, runs it in the CI `e2e` job and at the gate, so the two cannot drift (round 14 Q1, user, 2026-11-22). The walkthrough also gets real speech, from the user's own recordings (round 14 Q2 (b), user, 2026-11-22; which recordings and how they fit is round 15). The "11 duplicates" criterion was met at gate M1. Fakes still need `VI_ALLOW_FAKES=true` (ADR-0017). |
| 64 | Throwaway stacks (round 12 Q3, user, 2026-11-22) | Every test stack is its own Compose project with shifted ports and its own data folders under `.throwaway/<project>/`; the name `voiceintake` is refused; `compose-smoke` uses the same mechanism (ADR-0018, D19). |
| 65 | Licence notice and SPDX headers (round 12 Q4, user, 2026-11-22) | AGPL-3.0-or-later. `NOTICE` and the README read "Copyright (C) 2026 immersinn <immersinn@gmail.com>". Every hand-written code file carries `SPDX-License-Identifier: AGPL-3.0-or-later`, and `make check` fails on a missing header. Scope and form (round 14 Q3 (a), user, 2026-11-22): one line in hand-written code files only, not docs, config, lockfiles, fixtures or generated files. This reverses the "no per-file headers" default ADR-0019 was written with. Task 10.9. |
| 66 | Dependency licence check (round 12 Q5, user, 2026-11-22) | Trivy's licence scanner over the runtime and dev environments, `ui/node_modules` and both images, against `security/licenses.toml` (`deploy/license-check.py`, ADR-0019). |
| 67 | Anthropic key in the `api` container (round 13 Q1, F2, user, 2026-11-22) | Accepted: the API already holds the database password, so moving the key out gains little. Revisit with `add-db-backup` or the next change to `deploy/compose.yaml`. |
| 68 | Read-only container filesystems (round 13 Q2, rest of F6, user, 2026-11-22) | Not in M4. A stub change, `harden-container-runtime`, holds it; its details are written when it is picked up. |
| 69 | `cli` sees every removable drive (round 13 Q3, F7, user, 2026-11-22) | Accepted and documented in `docs/security.md`: mount propagation needs the whole `DEVICE_MOUNT_ROOT`, and the code never walks outside `--device`. |
| 70 | Digest pins (round 13 Q4, rest of F11, user, 2026-11-22) | Tag pins until Renovate is installed; then `pinDigests` in `renovate.json`. That is one line, so it is a backlog note (`openspec/backlog.md`), not a change. |
| 71 | Formula cells in `manifest.csv` (round 13 Q5, F14, user, 2026-11-22) | Accepted and documented: the manifest is never opened as a spreadsheet, and escaping would alter names that start with `-` or `+`. The `csv_cell` escaping added in M4 is removed. The manifest stays as the off-database copy of the ID-to-name map (ADR-0003). |
| 72 | Fakes banner (round 13 Q6, user, 2026-11-22) | `fakes_active` in `GET /health` and a UI banner are a backlog item after M4 (`openspec/backlog.md`). |
| 73 | Isolated tagging agent (UAT M4 step 2, user, 2026-11-22) | Not in M4. The stub change `isolate-tagging-agent` would run the classifier in its own container, the only one holding the Anthropic key, behind a side-car that screens and routes its requests. It would resolve F2 (row 67). |
| 74 | UAT M4 sign-off on automated runs (UAT M4 step 1, user, 2026-11-22) | The user does not run the fresh-stack run by hand: the agent starting a new stack and passing every automated UAT suite on it (`make fresh-run` with `make test-live` and `make e2e`, `make walkthrough`) is the step 1 sign-off. The results go in `phase-4-uat-plan.md`. The README, licence and walkthrough steps are signed off. |
| 75 | Setup skill (UAT M4 step 3, user, 2026-11-22) | A project skill, `project-setup`, walks a new user through getting the project running, from prerequisites and `.env` to the first healthy stack and the host trigger. It points to the README and `docker-stack` rather than repeating them. Built in M4 as task 10.10 (user, 2026-11-22), with no gate around it: the user tests it on first use and gives feedback then. |
| 76 | Real recordings in the fixtures (round 15 Q1, user, 2026-11-22) | The user let the agent pick. `tests/fixtures/audio/` now holds three of the user's own recordings: `261107_1220` (from M2), and `261120_1222` and `261120_1302` (VoiceIntake category, 10 s and 14 s, copied from `raw-data/` at the user's request). This relaxes row 61 for audio only: the walkthrough's notes stay synthetic, and adding another real recording still needs the user's explicit request. Their transcripts can appear in Playwright traces uploaded from a failed CI run. |
| 77 | Real speech on the fresh-run stack (round 15 Q2 (a), user, 2026-11-22) | The real recordings run in `make fresh-run`: real model, fake classifier, whose default answer puts every one in the Low queue (agent, 2026-11-22). The fake classifier only sees the transcript, so per-recording answers would mean storing the user's real words in a fixture, or a transcript hash that breaks when the model's output shifts between CPUs. The High and New queues are covered by the 13-note walkthrough. A Playwright suite (`ui/e2e/fresh/`) runs after `make test-live` and `make e2e`. It checks each recording's transcript (segments and timestamps, never the words) and its queue, then accepts, changes and discards one each through the UI. The 13-note walkthrough keeps the fake engine. Task 10.11. |
| 78 | Front matter follows a later duplicate (round 15 Q3, left to the agent by the user, 2026-11-22) | Found by `make fresh-run`. The user noted that live, the recorder is plugged in before transcription; the order still happens after a `vi backfill` (as at M1) whenever the worker finishes before the plug-in, so the agent kept the small fix: a backfilled recording transcribed before a duplicate transfer kept an empty `device_path` in its transcript's front matter. Now, when a transfer fills `device_path` on a recording that already has a transcript, it rewrites the front matter in place, so every field equals the database again (transcription spec, "Markdown transcript output"). `make fresh-run` then runs in the real order, with no worker hold. Task 10.12. |

## Open Questions

None blocking. Rounds 1–15 are answered; rows 23–78 record the round-5 to round-15 outcomes, the phase 2 review (row 39), the phase 3 choices (rows 56–58), the UAT M3 outcomes (rows 59–62), the M4 rounds and UAT (rows 63–78) and the
UAT M2 plan (row 47).

- **Trace-file growth (task 7.9, closed 2026-11-21).** Measured 2026-11-19 with the 17 `tag` jobs still queued: an open
  status page polled every 5 s and `traces.jsonl` grew about 9 MB an hour, so the 50 MB × 10 rotation held about two and a half
  days. Measured again 2026-11-21 after M3 ran the jobs: the current file grew 5.3 MB in 26 hours (0.2 MB an hour), through UAT,
  the re-tags and the idle 30 s polling, so the rotation holds well over two months of traces. No fix is needed. Metrics are now
  the largest stream (a 50 MB file every 10 to 14 hours, so about four days kept); `openspec/backlog.md` notes it next to the
  log tools.

- **Jaeger from the JSONL files (round 7 Q2, parked).** The contrib collector image (0.165.0) ships the `otlpjsonfile` receiver,
  which tails the files `file/traces` writes and re-emits them as OTLP. A second traces pipeline (`otlpjsonfile` on
  `/logs/otel/traces*.jsonl` → `otlp/jaeger`) would let Jaeger show every run regardless of when it was started. Caveats: with
  `start_at: beginning` every collector restart replays the whole history into Jaeger's in-memory store (duplicates), and with
  `start_at: end` it only helps while the collector runs, which the current exporter already covers. Worth revisiting if Jaeger
  gets persistent storage; until then `traces.jsonl` is the record.
