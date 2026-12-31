# VoiceIntake documentation

Living, current-state architecture docs. OpenSpec changes under `openspec/changes/` are deltas; these files describe how the system is (or, while `Status: planned`, will be). Kept in sync by the `architecture-docs-sync` skill.

## Reading order

1. [architecture/conceptual.md](architecture/conceptual.md): actors, use cases, capabilities, goals and non-goals, context diagram.
2. [architecture/logical.md](architecture/logical.md): services, classifier graph, data flow, state machines, sequences.
3. [architecture/physical.md](architecture/physical.md): Compose services, volumes, host trigger, telemetry path, CI and merge policy.
4. [data-model.md](data-model.md): ER diagram, constraints, status enums, error codes.
5. [interfaces.md](interfaces.md): API, CLI, UI routes, config keys, metrics and spans.
6. [adr/](adr/): architecture decision records (below).
7. [runbook.md](runbook.md): operating the system; branch protection.
8. [walkthrough-m1.md](walkthrough-m1.md), [walkthrough-m2.md](walkthrough-m2.md): hands-on tours of milestones 1 and 2.
9. [licensing.md](licensing.md): the licence, the dependency licence policy and its check.
10. [security.md](security.md): threat model: assets, trust boundaries, what leaves the machine, review findings F1 to F14 and residual risks.

## Index

| Doc | Holds |
| --- | --- |
| [architecture/conceptual.md](architecture/conceptual.md) | Actors, use cases, seven capabilities, goals, non-goals, C4 context diagram |
| [architecture/logical.md](architecture/logical.md) | Services, classifier graph, data flow, state machines, sequences |
| [architecture/physical.md](architecture/physical.md) | Compose, volumes, ports, profiles, host systemd trigger, telemetry, CI |
| [data-model.md](data-model.md) | Tables, constraints, enums, error codes (migrations 0001 to 0008) |
| [interfaces.md](interfaces.md) | API, CLI, UI routes, config, metrics, spans |
| [runbook.md](runbook.md) | Setup, host trigger, backups and restore, troubleshooting, branch protection, dev environment |
| [walkthrough-m1.md](walkthrough-m1.md) | User script for trying out milestone 1 (stack, backfill, transfer, admin pages, host trigger, telemetry) |
| [walkthrough-m2.md](walkthrough-m2.md) | User script for trying out milestone 2 (the worker's model, transcription, `vi transcribe`, transcript panel) |
| [evaluations/transcription/README.md](evaluations/transcription/README.md) | Published transcription model comparisons and how the transcription model was chosen |
| [licensing.md](licensing.md) | AGPL-3.0-or-later, what carries the licence, the dependency licence policy and `make license-check` |
| [security.md](security.md) | Threat model, M4 review findings and their status, residual risks |
| [adr/0001-postgres-backed-job-queue.md](adr/0001-postgres-backed-job-queue.md) | Postgres job queue instead of Redis/Celery |
| [adr/0002-systemd-path-trigger-wait-for-unplug.md](adr/0002-systemd-path-trigger-wait-for-unplug.md) | systemd `.path` trigger, wait-for-unplug, udev fallback |
| [adr/0003-uuidv7-id-named-files-with-manifest.md](adr/0003-uuidv7-id-named-files-with-manifest.md) | UUIDv7 ID-named files and manifest |
| [adr/0004-no-fallback-category.md](adr/0004-no-fallback-category.md) | No fallback category, reserved names |
| [adr/0005-per-request-category-keys.md](adr/0005-per-request-category-keys.md) | Per-request category keys for the LLM |
| [adr/0006-parakeet-sherpa-onnx-cpu.md](adr/0006-parakeet-sherpa-onnx-cpu.md) | Parakeet-TDT 0.6B v3 via sherpa-onnx on CPU (model choice superseded by ADR-0022) |
| [adr/0007-jsonl-first-telemetry-jaeger-profile.md](adr/0007-jsonl-first-telemetry-jaeger-profile.md) | JSONL-first telemetry, Jaeger behind a profile |
| [adr/0008-category-assignment-on-recording.md](adr/0008-category-assignment-on-recording.md) | Category assignment stored on the recording |
| [adr/0009-no-re-transcription.md](adr/0009-no-re-transcription.md) | No re-transcription in the initial scope (superseded by ADR-0022) |
| [adr/0010-one-change-gated-milestones.md](adr/0010-one-change-gated-milestones.md) | One change in gated milestones with CI and quality gates |
| [adr/0011-always-configured-jaeger-exporter.md](adr/0011-always-configured-jaeger-exporter.md) | Collector's Jaeger exporter always configured; the profile only adds the container |
| [adr/0012-device-id-label-fallback-in-containers.md](adr/0012-device-id-label-fallback-in-containers.md) | `device_id` falls back to the volume label inside containers |
| [adr/0013-pinned-model-download-from-sherpa-onnx-release.md](adr/0013-pinned-model-download-from-sherpa-onnx-release.md) | Model fetched from the sherpa-onnx `asr-models` release, sha256-pinned, `.complete` marker (superseded by ADR-0022) |
| [adr/0014-langchain-only-model-access.md](adr/0014-langchain-only-model-access.md) | The model is reached through LangChain only; its errors are classified through `langchain_core` |
| [adr/0015-review-and-classifier-input-signals.md](adr/0015-review-and-classifier-input-signals.md) | Review method, transcript-problem flag and note, classifier input hash and `vi.review.decisions` kept for later evaluation |
| [adr/0016-no-text-in-telemetry.md](adr/0016-no-text-in-telemetry.md) | No transcript, prompt or note text in telemetry; FastAPI's built-in telemetry replaces the contrib instrumentor |
| [adr/0017-fakes-in-the-stack-behind-explicit-opt-in.md](adr/0017-fakes-in-the-stack-behind-explicit-opt-in.md) | Fake STT engine and fake model selectable in a stack only with `VI_ALLOW_FAKES=true` |
| [adr/0018-throwaway-stacks-as-separate-compose-projects.md](adr/0018-throwaway-stacks-as-separate-compose-projects.md) | Throwaway stacks are separate Compose projects of the same file; `compose-smoke` no longer touches the live stack |
| [adr/0019-agpl-with-dependency-licence-check.md](adr/0019-agpl-with-dependency-licence-check.md) | AGPL-3.0-or-later and a Trivy-based dependency licence check |
| [adr/0020-end-to-end-validation-on-a-fresh-stack.md](adr/0020-end-to-end-validation-on-a-fresh-stack.md) | End-to-end validation on a fresh throwaway stack (`make fresh-run`), not the live stack and the recorder |
| [adr/0021-reference-free-model-comparison.md](adr/0021-reference-free-model-comparison.md) | Reference-free model comparison by multi-model agreement and adjudication |
| [adr/0022-adopt-fluid-speech-pro.md](adr/0022-adopt-fluid-speech-pro.md) | Adopt fluid-speech-pro, ship it in the worker image, allow re-transcription of outdated transcripts, report the worker's status through the database |
| [adr/0023-public-snapshot-of-main.md](adr/0023-public-snapshot-of-main.md) | Public snapshots of `main`, with Actions off in the public repository |

Last synced: publish-public-snapshot (ADR-0023, publish workflow), 2026-12-30
