## Why

Voice notes captured on a Sony IC RECORDER pile up as unnamed mp3s (`YYMMDD_HHMM.mp3`). Today, getting value out of them means manually
copying, transcribing and sorting each file. VoiceIntake automates the intake: **transfer → transcription → tagging**, with a human
reviewing tags only where judgment is needed. This produces a reliable, traceable corpus of notes for downstream workflows
(issues, stories, articles), which are out of scope here.

Source: voice note `transcriptions/261109_1647.md` plus the user's answers in `questions/phase1-3-open-questions.md`,
`questions/round-2-open-questions.md` and `questions/round-3-follow-ups.md`. The plan review of 2026-11-12 raised the items in
`questions/round-4-review-follow-ups.md`, now answered and applied. (Paths starting with `questions/` are relative to this change's folder.)

## What Changes

- **Phase 1 – Transfer.** Detect the recorder when it mounts (`/run/media/<user>/IC RECORDER`). Recursively discover new recordings under
  `REC_FILE/`, skipping excluded folders (default `RADIO01`). Register each file in the DB before copying it, copy it into the raw-data
  store as `raw-data/<recording_id>.<ext>`, verify by hash, and then *move* (never delete) the source into a flat `ARCHIVE/` folder on
  the device, renamed to its recording ID. Deduplication by hash applies only to successfully transferred recordings, so failed copies
  are retried. The original device path is kept in the DB and in `raw-data/manifest.csv`, which is rewritten after every run.
- **Phase 2 – Transcription.** Transcribe verified recordings locally on CPU with NVIDIA Parakeet-TDT 0.6B v3 (ONNX) inside the
  worker container, behind a swappable engine interface. Write Markdown transcripts and link each source recording to its transcript
  in the DB. A recording is transcribed once; failed runs can be retried but a finished transcript is never replaced in this change.
  Benchmarking against other engines is deferred to a later change.
- **Phase 3A – Automated tagging.** A LangChain-based classifier (Claude API by default, with a swappable model) assigns each transcript
  to a known category ("box"). When confidence is low, it records its best known category **and** may propose a new one. Every
  suggestion is tied to a versioned classifier state. There is **no `other` / fallback category**. The initial seed set is Journal,
  Article and VoiceIntake (kind `project`).
- **Category management.** Category definitions live in PostgreSQL, identified by a permanent UUID with an editable name (no slug). A
  Categories page lets the user view and edit them. Every edit bumps the category's version by 1 and keeps the full history. Each
  suggestion and review records the category version it used, and editing a category flags its pending suggestions for optional re-tagging.
- **Phase 3B – Human-in-the-loop review.** A web UI groups pending suggestions into **high-confidence**, **low-confidence** and
  **suggested-new-category** queues, where the reviewer accepts or changes the category, accepts or rejects a proposed new category, or
  discards a junk recording. Each decision writes the recording's **category assignment**, the single place the current category of a
  note lives, so re-tagging never silently reopens a reviewed note.
- **Pipeline status / admin.** A web UI page and API showing every recording's transfer state and pipeline stage as two independent
  axes (archiving can lag transcription), with errors and retry actions, plus transfer-run history and a recording detail page.
- **Observability.** OpenTelemetry traces, metrics and logs for every phase: local JSONL first, then Jaeger for traces.
- **Platform.** A Docker Compose stack (PostgreSQL, Python API/worker, React UI, OTel Collector, Jaeger behind a profile), a `vi` CLI
  exposing `transfer`, `transcribe`, `tag`, `status`, `backfill` and `archive-map`, a host-side systemd trigger that runs a transfer
  on plug-in and waits for unplug so it fires exactly once per plug-in, and a GitHub Actions CI workflow built up milestone by milestone.
- **Delivery.** One change in five milestones (0: repo and CI skeleton; 1: stack, transfer, admin panel; 2: transcription and its UI;
  3: tagging, review and categories with their UI; 4: end-to-end and docs). Each milestone ships its own UI and ends with a gate: CI
  green, a UAT checklist on real data, and feedback recorded in `questions/uat-m<N>.md`.

## Capabilities

### New Capabilities

- `recording-transfer`: Device detection, recursive discovery under `REC_FILE/`, status-scoped hash deduplication, copying with per-file verification, on-device archiving, the transfer ledger, the original-name manifest and backfill.
- `transcription`: Local speech-to-text of verified recordings, Markdown transcript output and the recording→transcript linkage.
- `note-tagging`: The LangChain classifier, category registry (seed set, no fallback category, versioned definitions with history and a Categories page), confidence bucketing, new-category proposals and classifier versioning.
- `tag-review`: The category assignment on each recording, HITL review API and UI with high, low and new queues, the accept, change, accept-new, reject-new and discard actions, re-tag actions and bulk accept.
- `pipeline-status`: Per-recording state on two axes, the admin/status API and UI page, recording detail and transfer-run pages, and retrying failed stages.
- `observability`: OpenTelemetry traces, metrics and logs across all stages, JSONL export, and Jaeger export.
- `platform-runtime`: The Docker Compose stack and profiles, configuration keys, the `vi` CLI entry points, the host-side device trigger and the CI workflow.

### Modified Capabilities

None. This is a greenfield project with no existing specs.

## Impact

- **New code:** Python package (`voiceintake`: API, worker, CLI, classifier), React + Tailwind UI, DB migrations, and Compose files.
- **New systems:** PostgreSQL, Jaeger (plus an OTel Collector), and a containerized local STT model (Parakeet ONNX weights, about 0.7 GB, cached in a volume; CC-BY-4.0, so attribution goes in a NOTICE file).
- **External dependency:** Anthropic Claude API via LangChain (needs an API key; note text leaves the machine for classification).
- **Host integration:** A systemd user `.path` unit and service on the host (udev rule as fallback) to start a transfer when the
  recorder mounts, and a bind mount of the media path into the container.
- **File naming:** Files are named by recording ID everywhere: the device `ARCHIVE/`, `raw-data/` and `transcriptions/`. Original names
  are kept in the DB, in `raw-data/manifest.csv` and in transcript front matter. The 11 existing `raw-data/` files are renamed in place during backfill.
- **Data on the recorder:** Files are moved into `ARCHIVE/` on the device after verified copy. They are never deleted. `REC_FILE/RADIO01` is ignored.
- **Existing data:** The 11 mp3s already in `raw-data/` and the transcript in `transcriptions/` must be backfilled into the DB.
  The same files are still in `REC_FILE/` on the device and must be deduplicated by hash.
- **Follow-up change:** scheduled database backups are `openspec/changes/add-db-backup` (round-4 Q2), to be implemented after milestone 1.
- **Quality and security gates:** lint, types, tests with coverage, secret scanning, dependency and image scanning run locally
  (`make check`) and in CI from Phase 0; merge-blocking policy and ignore-file rules in design D19 (round 5); a written security review closes
  milestone 4.
- **New files:** `.github/workflows/ci.yml`, `renovate.json`, `.trivyignore.yaml`, `security/README.md`, the living architecture docs under `docs/` (created in milestone 0, kept in sync by the
  `architecture-docs-sync` skill), and the per-milestone `questions/uat-m<N>.md` gate records.
- **Repository conventions:** data directories (`raw-data/`, `transcriptions/`, `logs/`, `backups/`) are git-kept with a `.gitkeep`
  and content-ignored; `raw-data/manifest.csv` is the only tracked data file.
