# Conceptual architecture

Status: implemented (M1, M2, M3, M4; milestones gated 2026-11-16, 2026-11-19, 2026-11-21 and 2026-11-22); re-transcription is added by `adopt-fluid-speech-pro` (ADR-0022), built in its M1 and adopted on the live stack in its M2 (2026-12-15)

Source change: `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope` (proposal, design Context/Goals, D16). Requirements: `openspec/specs/`.

## Purpose

Voice notes captured on a Sony IC RECORDER pile up as unnamed mp3s (`YYMMDD_HHMM.mp3`). VoiceIntake automates the intake, **transfer, transcription, tagging**, with a human reviewing tags only where judgment is needed. The result is a reliable, traceable corpus of notes for downstream workflows (issues, stories, articles), which are out of scope.

## Actors

| Actor | Role |
| --- | --- |
| User / reviewer | Single local user. Plugs in the recorder, reviews tag suggestions, edits categories, retries failures. |
| Sony IC RECORDER | Source device: vfat USB volume with recordings under `REC_FILE/<folder>/`. Never has files deleted; files are moved into `ARCHIVE/`. |
| Anthropic Claude API | External classifier (via LangChain). Receives the first N characters of a transcript. |
| Host (systemd, udisks) | Mounts the device and triggers the transfer. |

## System context

```mermaid
flowchart TB
  user(["User / reviewer"])
  rec[["Sony IC RECORDER<br/>vfat USB volume"]]
  vi["VoiceIntake<br/>transfer, transcribe, tag, review (local Docker Compose stack)"]
  anth[["Anthropic Claude API<br/>external, transcript excerpts only"]]
  user -- "plugs in; reviews tags in the web UI; runs vi CLI" --> vi
  rec -- "recordings (read, then move into ARCHIVE/)" --> vi
  vi -- "first N chars of transcript + category list" --> anth
  anth -- "category suggestion" --> vi
```

## Use cases

1. Transfer new recordings when the recorder is plugged in (or via `vi transfer`), with hash verification and on-device archiving.
2. Transcribe each verified recording locally on CPU, with a speech model shipped inside the worker image.
   Re-transcribe recordings whose transcript was made by another model (`vi transcribe --outdated`); the replaced transcript is kept and the note is tagged again.
3. Tag each transcript automatically against known categories, with an optional new-category proposal.
4. Review suggestions in high-confidence, low-confidence and suggested-new queues; accept, change, accept or reject a new category, discard junk.
5. Manage categories (view, edit with versioning, activate or deactivate).
6. Monitor and repair: see every recording's transfer state and pipeline stage, retry failed stages, inspect transfer runs and traces.
7. Backfill existing raw files and map ID-named files back to original names.

See the user flow diagram in `docs/architecture/logical.md`.

## Capabilities

Each capability has a spec under `openspec/specs/`.

| Capability | Covers |
| --- | --- |
| `recording-transfer` | Device detection, discovery under `REC_FILE/`, hash dedup, verified copy, on-device archiving, transfer ledger, manifest, backfill. |
| `transcription` | Local speech-to-text, Markdown transcripts, recording to transcript linkage, replacing an outdated transcript and keeping the old one. |
| `note-tagging` | LangChain classifier, versioned category registry, confidence buckets, new-category proposals, classifier versions. |
| `tag-review` | Category assignment, review API and UI, queues and actions, re-tag, bulk accept. |
| `pipeline-status` | Two-axis state per recording, status API and UI, detail and transfer-run pages, retries, the worker's status (running, can transcribe). |
| `observability` | OpenTelemetry traces, metrics and logs; JSONL export; Jaeger. |
| `platform-runtime` | Compose stack and profiles, configuration, `vi` CLI, host trigger, CI. |

## Goals

- Phases 1 (transfer), 2 (transcription), 3A (automated tagging), 3B (HITL review) and a status/admin page.
- Idempotent, restartable, traceable stages; nothing on the recorder is ever deleted.
- A LangChain classifier with a swappable model; every suggestion tied to a classifier version.
- Telemetry in local JSONL from day one, Jaeger through a Compose profile.
- Everything runs with `docker compose up`.

## Non-goals

- Downstream workflows (notes to issues, stories, articles), summarization, search and embeddings.
- Multi-user support, authentication and remote access; the stack binds to localhost only.
- Speaker diarization and translation.
- Mobile UI polish; desktop browsers only.
- Benchmarking STT engines inside the pipeline: `vi compare` does it offline (ADR-0021); the pipeline keeps one engine behind the swappable interface.
- Pruning audio; everything in `raw-data/` is kept forever.
- Re-transcription from the UI or API: it is started from the CLI only (`vi transcribe --outdated`, ADR-0022). A recording whose transcript was made by the configured model is never transcribed again.
