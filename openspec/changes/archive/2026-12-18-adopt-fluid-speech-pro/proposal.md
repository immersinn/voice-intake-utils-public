## Why

`compare-transcription-models` compared the production model with five candidates on 20 of the user's recordings, without
reference transcripts (ADR-0021). `fluid-speech-pro` made 9.5 meaning errors per 1,000 words against 16.8 for the production
int8 Parakeet-TDT 0.6B v3 (difference −7.3, 95 % interval −10.1 to −4.5). The user accepted the report and chose to adopt it
(UAT M6, design row 93 of that change, 2026-12-11). Its hand-over, `HANDOFF.md` in
`openspec/changes/archive/2026-12-12-compare-transcription-models/`, lists what adoption involves.

Checked against the code, adoption needs more than the hand-over says (`design.md`, Context): there is no re-transcription path
(the "no re-transcription" rule of ADR-0009 is enforced in the worker, the CLI and the retry endpoint), tag supersede works per
transcript so a re-transcribed note would sit in the queue twice, the production download only knows sherpa-onnx release
archives, and the word-timestamp bug would be written into every new transcript.

## What Changes

- The production recognizer runs `fluid-speech-pro` (FluidVoice-Labs' ONNX build of a Parakeet v3 fine-tune, CC-BY-4.0,
  about 2.7 GB of fp32 files) in the existing sherpa-onnx engine with the settings of `ParakeetEngine`; no new engine.
  `STT_MODEL` is `FluidVoice-Labs/fluid-speech-pro-onnx`; the int8 models are removed, with no fallback (user, round 1 Q6).
- **The model ships in the worker image.** A build stage fetches the files at the pinned commit and checks each file's size and
  sha256; a separate `worker` image carries them, and the worker never downloads at runtime. The runtime download, the
  `model-cache` volume mount and `/api/health`'s `stt_model_cached` go (ADR-0013 superseded). Attribution goes in `NOTICE` and
  `docs/licensing.md`; transcript front matter names the model as before.
- **Re-transcription:** `vi transcribe --outdated` (and `--recording` for one) re-transcribes recordings whose `done` transcript
  was made by another model. The worker writes the next `version`, moves the old files to `transcriptions/_superseded/` and
  supersedes the old row in one transaction, recording why in a new `supersede_reason` column (one migration); a failure leaves the old transcript current. The retry endpoint allows a failed
  re-transcription.
- **Re-tagging:** the new transcript is tagged through the existing chain; storing its suggestion supersedes the note's other
  pending suggestions, and a tag job for a replaced transcript stores nothing. Reviewed notes come back flagged `already
  reviewed`, their assignments unchanged.
- **Word timestamps:** the `group_tokens` bug (backlog, compare design row 53) is fixed before any live re-transcription.
- A new ADR-0022 supersedes ADR-0009 ("no re-transcription"), the model choice in ADR-0006 and ADR-0013's runtime download.
- **Worker status:** the worker records whether it is running and can transcribe in a one-row database table; `/api/health`
  reports it in place of `stt_model_cached`, and the status page shows a banner when the worker is down or cannot transcribe.
- The live stack is switched and every recording re-transcribed and re-tagged in a second milestone, with the user's
  go-ahead and a `pg_dump` first. The change close-out deletes the comparison run's data folder after the user confirms; the
  committed summary stays.

Rounds [1](questions/round-1-adoption.md), [2](questions/round-2-image-and-follow-ups.md) and
[3](questions/round-3-worker-status.md) and [4](questions/round-4-copilot-review.md) are answered.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `transcription`: the model becomes `fluid-speech-pro`, shipped in the worker image; correct per-word timestamps;
  re-transcription of outdated transcripts with superseded files and the reason kept; `model_missing` replaces the download
  failure.
- `note-tagging`: re-tagging supersedes a note's pending suggestions across its transcripts, and a tag job for a replaced
  transcript stores nothing.
- `pipeline-status`: a failed re-transcription can be retried; the worker's status is recorded, reported by `/api/health` and
  shown as a status-page banner when something is wrong.

- `platform-runtime`: no model-cache volume (the model is in the worker image); CI builds, scans and licence-checks the
  `worker` image, whose model layer comes from the build cache or the pinned download.

## Impact

- Code: `stt/model_cache.py` (runtime download removed), `stt/model_files.py` (new), `stt/parakeet.py`, `stt/__init__.py`,
  `config.py`, `db/models.py` and migrations `0007_transcript_supersede_reason` and `0008_worker_status`, `transfer/backfill.py`,
  `worker/__main__.py` (status writes), `worker/transcribe.py`, `worker/tag.py`, `worker/commands.py`,
  `api/routers/recordings.py` (retry), `api/routers/system.py` and `api/schemas.py` (health), the UI status page (banner),
  `compare/engines/sherpa.py`, `compare/sample.py` and `compare/fetch.py` (shared file finder, int8 identity and VAD pin).
- Build and CI: `deploy/py.Dockerfile` (`model` and `worker` stages), `deploy/fetch-model.py`, `deploy/model-pins.json`,
  `deploy/compose.yaml`, `deploy/throwaway-stack.sh`, `deploy/fresh-run.sh`, the Makefile image targets, `ci.yml` and
  `stt-real.yml`; the heavy CI jobs carry a 2.7 GB cached layer.
- Docs: ADR-0022, ADR-0006/0009/0013 status lines, `docs/architecture/*` (physical: images, volumes, egress),
  `docs/data-model.md`, `docs/interfaces.md`, `docs/runbook.md` (switching models, re-transcribing, rolling back),
  `docs/security.md`, `docs/licensing.md`, `NOTICE`, `openspec/backlog.md`.
- Data: writes to the live database and `transcriptions/` when the re-transcription runs in M2, with the user's go-ahead;
  deletes `comparisons/01a20aec…/` at close-out after the user confirms.
- Depends on `compare-transcription-models` being squashed into `main` (PR 39 into its spec branch, then the squash).
