# observability Specification

## Purpose
Traces, metrics and logs through OpenTelemetry to local JSONL files (Jaeger optional), with no transcript, prompt or note text in any signal. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).

## Requirements
### Requirement: Traces for every pipeline stage
The system SHALL emit OpenTelemetry traces: `transfer.run` with child spans `transfer.file` > `transfer.hash`, `transfer.copy`,
`transfer.verify`, `transfer.archive`; `transcribe.job` with `stt.decode`, `stt.vad`, `stt.recognize`; `tag.job` with the LangChain
spans from `opentelemetry-instrumentation-langchain`, plus `tagging.validate` and `tagging.repair`; and FastAPI request spans.
Every span working on a recording SHALL carry `vi.recording_id`; transcription spans SHALL carry `stt.model` and `stt.audio_seconds`;
tagging spans SHALL carry `vi.classifier_version`. The trace ID of each run or job SHALL be stored in `trace_id` on `transfer_runs`,
`recordings`, `jobs`, `transcripts` and `tag_suggestions`. Requests to `GET /api/health`, and the queries they run, SHALL NOT be
traced or counted in the HTTP metrics: the health checks poll every few seconds and would rotate the pipeline spans out of the
JSONL files (round 10 Q2). A health check that fails SHALL still be logged at WARNING with the error type, so the failure
reaches the logs without a trace (round 10 Q2, task 7.9).

#### Scenario: Health checks not traced
- **WHEN** the Compose health check calls `GET /api/health`
- **THEN** no span and no HTTP metric is written for that request or its `SELECT 1`

#### Scenario: Failed health check logged
- **WHEN** `GET /api/health` cannot reach the database
- **THEN** it returns 503 with `db: error`, and a WARNING log record naming the error type goes to stdout and to the collector, with no span

#### Scenario: Trace linkage
- **WHEN** a transcription job completes
- **THEN** `transcripts.trace_id` is set, and that trace contains a `transcribe.job` span with attributes `vi.recording_id`, `stt.model` and `stt.audio_seconds`

#### Scenario: Error recorded on span
- **WHEN** any stage fails
- **THEN** the span status is ERROR with the exception recorded, and the span attribute `vi.error_code` equals the `error_code` stored on the owning row

### Requirement: Structured logs and metrics
The system SHALL write JSON logs to stdout and to the collector, each carrying `trace_id` and `span_id` when inside a span. It SHALL
emit at least these metrics: `vi.transfer.files` (counter, attribute `outcome`), `vi.transfer.failures` (counter, attribute
`error_code`), `vi.stt.rtf` (histogram), `vi.stt.audio_seconds` (counter), `vi.tagging.latency_ms` (histogram),
`vi.tagging.tokens` (counter, attribute `direction = input|output`), `vi.tagging.repairs` (counter), `vi.jobs.failed` (counter,
attributes `kind`, `error_code`), `vi.review.pending` (observable gauge, attribute `bucket`, read from the DB by the worker every
`METRICS_GAUGE_S`, default 30 s) and `vi.review.decisions` (counter, attributes `action`, `bucket`, `method = single|bulk` and
`transcript_issue = true|false`, incremented once per stored review, with no text and no ids; the review note SHALL NOT appear in
any log, span or metric; round 11 Q4).

#### Scenario: Log correlation
- **WHEN** a log line is written inside a traced operation
- **THEN** it includes `trace_id` and `span_id`

#### Scenario: Pending gauge
- **WHEN** 3 `high`, 2 `low` and 1 `new` suggestions are pending
- **THEN** within `METRICS_GAUGE_S` the metrics export contains `vi.review.pending` with values 3, 2 and 1 for those buckets

#### Scenario: Decision counter
- **WHEN** the reviewer accepts one `low` item with the transcript-problem box ticked and a note, and bulk-accepts 10 `high` items
- **THEN** the metrics export contains `vi.review.decisions` with 1 for (`accept`, `low`, `single`, `true`) and 10 for (`accept`, `high`, `bulk`, `false`), no metric attribute holds an ID, and the note text appears in no metric, log line or span

### Requirement: Local JSONL export first
The OTel Collector SHALL persist traces, logs and metrics as JSONL files under `logs/otel/` on the host (`traces.jsonl`,
`metrics.jsonl`, `logs.jsonl`), rotated at `OTEL_FILE_ROTATE_MB` (default 50 MB) keeping `OTEL_FILE_KEEP` (default 10) files.
No telemetry backend SHALL be required to run the system. When `OTEL_EXPORTER_OTLP_ENDPOINT` is unset or unreachable, each Python
process SHALL fall back to writing its own `logs/otel/<service>-<pid>.jsonl` so the one-shot CLI never loses telemetry.

#### Scenario: No backend running
- **WHEN** Jaeger is not running
- **THEN** every service starts and processes work, and new spans appear in `logs/otel/traces.jsonl`

#### Scenario: Collector down
- **WHEN** `vi transfer` runs while the collector is unreachable
- **THEN** the run completes and its spans are written to `logs/otel/vi-cli-<pid>.jsonl`

### Requirement: Jaeger trace viewing
The system SHALL send traces to Jaeger when the Compose profile `tracing` is active (`docker compose --profile tracing up`), with no
code change and with JSONL export continuing alongside. Jaeger storage is in-memory; JSONL is the durable record.

#### Scenario: Enable Jaeger
- **WHEN** the stack starts with profile `tracing`
- **THEN** traces for new pipeline runs appear in the Jaeger UI (port 16686) under the service names `vi-api`, `vi-worker` and `vi-cli`

