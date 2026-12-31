# ADR-0007: JSONL-first telemetry with Jaeger behind a Compose profile

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 2 (resolved decision 7)
- Context: Telemetry is wanted from day one for every phase, but a single-user local tool should not need a tracing UI running all the time. Jaeger only handles traces and its default storage is in memory.
- Decision: All Python processes export OTLP/HTTP to an OTel Collector, which writes rotated JSONL files under `logs/otel/`. Jaeger v2 is added by the Compose profile `tracing` and is a collector-config change only. Processes fall back to a local SDK JSONL exporter when the collector is unreachable. Logs also go to stdout as structured JSON.
- Consequences:
  - Durable local record with no extra services by default; Jaeger is one flag away with no app changes.
  - Jaeger traces are lost on restart (in-memory); JSONL is the record. Badger storage can be added later.
  - No UI for logs and metrics; `grafana/otel-lgtm` can replace Jaeger later.
  - The OTel logs SDK is still in development, so versions are pinned.
- Alternatives considered:
  - Jaeger always on: more moving parts for a local tool.
  - Grafana LGTM from the start: heavier; revisit later.
  - Direct SDK file exporters only: no path to a trace UI without app changes.
