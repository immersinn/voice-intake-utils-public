# ADR-0011: The collector's Jaeger exporter is always configured; the profile only adds the container

- Status: Accepted (2026-11-15) · Supersedes: — (refines the mechanism in ADR-0007) · Change: add-voiceintake-initial-scope · Round: M1 implementation
- Context: ADR-0007 said Jaeger is "a collector-config change only" behind the `tracing` Compose profile. Compose profiles can add or skip containers but cannot switch a collector pipeline exporter, and the contrib collector image has no shell or templating to generate a second config. Two config files selected by profile would double the surface to keep in sync.
- Decision: `deploy/otel-collector.yaml` always lists `otlp/jaeger` (endpoint `jaeger:4317`, 3 s timeout, retries and sending queue disabled) in the traces pipeline next to `file/traces`. The `tracing` profile adds only the `jaeger` container. Without the profile the hostname does not resolve, so the exporter logs one warning per trace batch and drops that copy of the data; `file/traces`, `file/metrics` and `file/logs` are unaffected.
- Consequences:
  - One collector config, tested the same way with and without the profile; turning tracing on is `--profile tracing` and no config edit, so the app and the collector never change.
  - The collector log carries a repeated, expected warning while tracing is off (documented in the runbook troubleshooting table); dropped spans never block the durable JSONL record.
  - No retry or queue means no memory growth while Jaeger is absent, but a Jaeger restart loses the spans sent meanwhile.
  - The JSONL record rotates (`OTEL_FILE_ROTATE_MB` × `OTEL_FILE_KEEP`, 500 MB by default). Health-check requests (`/api/health` and its probe query) are not traced (`telemetry.UNTRACED_PATHS`, passed to FastAPI's built-in telemetry as its `exclude` hook, with `telemetry.UntracedRequests` suppressing the request's SQL spans, 2026-11-18): they were 86 % of all spans and would have rotated the pipeline spans out in about two weeks.
- Alternatives considered:
  - Two collector configs selected per profile: more files to keep consistent, and the file mount would depend on the profile.
  - Retries and a sending queue on the Jaeger exporter: would buffer spans in the collector indefinitely when Jaeger is not running.
  - Dropping the exporter and sending spans from the apps to Jaeger directly: loses the single fan-out point decided in ADR-0007.
