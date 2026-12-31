## Context

`compare-transcription-models` (archived 2026-12-12) measured `fluid-speech-pro` at 9.5 meaning errors per 1,000 words against
16.8 for the production int8 Parakeet-TDT 0.6B v3, and the user chose to adopt it (UAT M6, that change's design row 93). Its
`HANDOFF.md` lists five steps: run the model in the production recognizer, pin and download it, write the ADRs, re-transcribe
and re-tag every recording, and optionally re-run the comparison.

Reading the code against that list shows the hand-over understated three things:

1. **There is no re-transcription path.** "Already exists" in the hand-over refers to the `version` column and the suggestion
   supersede path, but the rule of ADR-0009 is enforced in code: `worker/transcribe.py` `has_done_transcript` makes a job for a
   recording with any `done` transcript finish with no work, `vi transcribe --recording` exits 2 "already transcribed", and
   `POST /recordings/{id}/retry {stage: transcribe}` answers 409. Nothing moves a `done` transcript to `superseded` except the
   one-off backfill import, and `transcriptions/<id>.md` would be overwritten in place, leaving the old row pointing at the new
   text.
2. **Tag supersede is per transcript.** `worker/tag.py` supersedes only the `pending` suggestion of the *same* transcript. A
   re-transcribed recording gets a new transcript id, so its old pending suggestion would stay `pending`, and the review queue,
   which lists every pending suggestion, would show the note twice. A tag job for the old transcript that is in flight when the
   switch commits could also store a suggestion on the replaced transcript.
3. **The model is a different shape.** `stt/model_cache.py` downloads one `.tar.bz2` from a sherpa-onnx release at the
   worker's first start into the `model-cache` volume (ADR-0013). Fluid is a Hugging Face snapshot: `encoder-model.onnx` with an
   external `encoder-model.onnx.data`, `decoder.onnx` and `joiner.onnx` with theirs (`decoder.onnx.data`,
   `joiner.onnx.data`) and `vocab.txt`, seven files and about 2.7 GB, at revision
   `fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581`. The comparison fetched it with `huggingface_hub`, which is only in the `compare`
   extra, and `compare/engines/sherpa.py` already knows the file names.

Smaller gaps found on the way: the production `words` bug (backlog, the compare change's row 53) would be written into every
new sidecar if re-transcription runs before it is fixed; `vi compare sample` hard-codes the int8 baseline, so it finds no
eligible recording once every transcript is Fluid's; and there is no scheduled database backup yet (`add-db-backup` is a stub),
so the live run needs a manual `pg_dump` first.

The corpus is small: 24 recordings and 3,716 s of audio on 2026-11-22 (the initial change's walkthrough). At the fp32 real-time
factor of 0.25 that is about 15 minutes of CPU, and about one Haiku call per note for tagging.

Rounds 1 to 3 are answered (2026-12-12 and 2026-12-13). The user chose to ship the model in a separate worker image instead of downloading it
at runtime, to drop the int8 fallback, to delete the comparison data at close-out and to drop the before-and-after signals.
In round 3 the user chose a worker status in the database, written every 5 min, to replace the api's model check (D9).

## Goals / Non-Goals

**Goals:**

- Production transcribes new recordings with `fluid-speech-pro` in the existing sherpa-onnx recognizer. The model ships in the
  worker image, fetched at build time at the pinned commit, so the worker works offline from its first start.
- A deliberate, repeatable re-transcription path: every recording whose current transcript was made by a model other than the
  configured one can be re-transcribed, the old transcript kept as `superseded` with its files and the reason, and the note
  re-tagged without duplicate queue items or lost reviews.
- Word timestamps are right in every transcript the switch writes.
- The api reports whether the worker is running and can transcribe, which `stt_model_cached` approximated before (D9).
- ADRs and `docs/` describe the system as built.

**Non-Goals:**

- A new engine or runtime (`qwen3-asr-1.7b` would need Transformers; not chosen).
- An int8 fallback (user, round 1 Q6). After the switch is accepted, no rollback beyond fixing forward (round 4 Q1); during
  the live rollout a rollback reverts the code and restores the pre-switch backup (row 42).
- Re-running the comparison, or making the compare baseline configurable (round 1 Q10: backlog only).
- Container memory limits (round 1 Q8: not needed now; `harden-container-runtime` owns limits) and read-only filesystems.
- Scheduled backups (`add-db-backup`).
- A UI or API action to start re-transcription (round 1 Q1).
- Showing the supersede reason in the API or UI (round 1 Q4).
- A before-and-after `vi compare signals` run (user, round 2 Q4: "that's what the whole previous spec was for").

## Decisions

### D1. The model ships in the worker image

`deploy/py.Dockerfile` gains two stages (round 1 Q5; round 2 Q1):

- **`model`**: a build stage that runs `deploy/fetch-model.py` (stdlib only: `urllib`, `hashlib`) to download the seven recognizer
  files (row 36) of `FluidVoice-Labs/fluid-speech-pro-onnx` from `https://huggingface.co/<repo>/resolve/<commit>/<file>` at the pinned
  commit, plus the pinned Silero VAD file. Each file's size and sha256 are checked against a pin list committed beside the
  script (`deploy/model-pins.json`), and the build fails on any difference. The commit alone names the files but does not check
  the bytes the CDN serves; the hashes do (round 2, decisions so far).
- **`worker`**: the existing runtime image plus `COPY --from=model` into `/opt/models/fluid-speech-pro/` (read-only, owned by
  root), with the model layer placed before the OS-refresh layer so `make images` and CI re-run only the refresh and keep the
  2.7 GB layer cached. `NOTICE` in the image already travels in `/usr/share/doc/voiceintake/`.

Compose's `worker` service builds `target: worker` as image `${VI_IMAGE_WORKER:-vi-worker}`; `api`, `migrate` and `cli` keep the
small `vi-py` image. The worker no longer mounts `model-cache`; Compose stops declaring the volume, which leaves the existing
volume (holding the int8 archive) untouched on the host; the runbook says how to remove it.

In code, `stt/model_cache.py`'s runtime download (`ensure_model`, `Pins`, `MODEL_PINS`, `http_download`) is replaced by a
resolver for the baked folder: `stt/model_files.py` finds the files by name (moved from `compare/engines/sherpa.py`, which then
imports it) and checks the folder's marker, written by the build with the commit. A missing or wrong folder makes engine creation
fail with `model_missing` (the worker defers jobs as it does today for a failed download, with that code). `STT_MODEL` stays a
setting whose only accepted value is `FluidVoice-Labs/fluid-speech-pro-onnx`; `STT_ENGINE` stays `parakeet` or `fake`.
`MODEL_CACHE_DIR` is retired. `ensure_vad` stays for the compare cache, with its pin moving to `compare/`.

An existing install has `STT_MODEL=nvidia/parakeet-tdt-0.6b-v3` written in its `.env` (from `.env.example`), and a code default
does not override it. `.env.example` gets the new value. A worker that starts with the old value reports `stt_state =
config_error` (D9, so the status page says so) and defers jobs with `transcribe_error`, writing nothing. M2 has the user update
`STT_MODEL` in `.env` before the restart and checks `/api/health` for the Fluid identity and `ready` before any job is queued
(Copilot on PR 44, finding 4).

`/api/health` drops `stt_model_cached`: the api runs the small image and cannot see the worker's files. The worker reports its
model state through the database instead (D9).

Transcripts record `engine = parakeet`, `model_name = FluidVoice-Labs/fluid-speech-pro-onnx` and
`model_version = rev:fa588e9f87f1b9ad` (the first 16 hex characters of the commit).

### D2. Re-transcription replaces only an outdated transcript

The configured model identity is `(model_name, model_version)` from the baked pin (or the fake engine's info), computed without
loading the model, in one helper the CLI, the API and the worker share. A `done` transcript is **current** when its identity
equals the configured one, and **outdated** otherwise.

- `has_done_transcript` becomes "has a current `done` transcript". A job for a recording whose transcript is already current
  still finishes with no work, so a queued duplicate, a second sweep or a race costs nothing. So does a job for a recording that
  has a `done` transcript and was discarded after the job was queued (a first transcription of a discarded recording runs as
  today).
- `vi transcribe --outdated` (new) queues a `transcribe` job for every `verified` or `archived`, non-discarded recording whose
  `done` transcript is outdated and that has no queued or running `transcribe` job. It prints `queued N recording(s)` and how
  many were skipped as discarded or already queued. Exactly one of `--pending`, `--recording` and `--outdated`.
- `vi transcribe --recording ID` also queues a recording whose `done` transcript is outdated; exit 2 "already transcribed with
  the configured model" when it is current, and for a discarded recording.
- `POST /recordings/{id}/retry {stage: transcribe}` re-queues a failed job when the recording has no `done` transcript or only an
  outdated one; 409 `stale_status` stays for a current one.
- No UI control and no new endpoint (round 1 Q1).

### D3. The switch is one transaction, with the old files and the reason kept

The transcript row already stores its own `md_path` and `json_path`, and the current transcript of a recording is its one `done`
row (the partial unique index `uq_transcripts_done`), so no "current path" column is needed: the switch rewrites the replaced
row's paths (round 1 Q4 answer; the question it raised is answered in round 2's introduction). A new nullable column records
why a transcript was superseded:

| Column | Type | Rule |
| --- | --- | --- |
| `transcripts.supersede_reason` | `text`, nullable | set if and only if `status = 'superseded'` (CHECK `ck_transcripts_supersede_reason`); written by code, never transcript text; not exposed in the API or UI |

Migration `0007_transcript_supersede_reason` adds the column, fills it for the existing `superseded` rows (the backfilled
`small.en` imports) with `imported by backfill: faster-whisper small.en`, then adds the CHECK. Its downgrade drops both. The
backfill writes the same text for new imports. A re-transcription writes
`model switch: <old model_name> <old model_version> -> <new model_name> <new model_version>`.

The worker's `_start_transcript` inserts version `max + 1` as `running` beside the outdated `done` row (the partial unique
indexes allow one of each). `_finish` then, under the existing job and recording locks:

1. locks the outdated `done` row `FOR UPDATE`;
2. copies its `.md` and `.json` to `transcriptions/_superseded/<id>.v<old version>.md` and `.json` (the backfill's folder and
   naming), each through a temporary name and a rename, so a copy that exists is complete. A copy that already exists is kept,
   never overwritten: it is the original, left by an earlier attempt that crashed after copying (when `<id>.md` may already
   hold the new text). Its front matter must name the old row's `model` and `model_version`, else the job fails with
   `transcribe_error` and touches nothing;
3. writes the new transcript to temporary names and renames them over `transcriptions/<id>.md` and `.json`;
4. sets the old row `superseded` with the `_superseded` paths and its `supersede_reason`, then the new row `done`, completes the
   job and queues the `tag` job, and commits.

On any exception before the commit, the new files are removed and the original `<id>.md` and `.json` restored from the copies,
as `_finish` and the backfill undo today. A hard crash inside that window leaves `<id>.md` with the new text while the database
still points at it as the old version; the original is safe in `_superseded/`, and the retry (step 2 keeps the copy) completes
the switch (Copilot on PR 44, finding 1). Readers that open a transcript file (the review item's excerpt, the recording detail)
take a `FOR SHARE` lock on the recording row first, so they wait for a switch in progress and then read the committed paths
(finding 5); the wait is the length of two file writes and a commit. A failed re-transcription leaves the
outdated transcript `done` and current in the UI; the recording shows stage `failed` with Retry, as any failed job.

### D4. One pending suggestion per note

When the tag worker stores a new suggestion, it supersedes every `pending` suggestion of **any** transcript of the same
recording, not only its own transcript's (round 1 Q3: at suggestion time, so the note never leaves the queue between the switch
and the new suggestion). After it takes its existing share lock on the recording, it re-reads its transcript and stores nothing
when the transcript is no longer `done` (it was replaced while the model call ran). D3 holds the recording row `FOR UPDATE`, so
the switch and the store never interleave.

The queue keeps one active `tag` job per recording (`uq_jobs_active`), so the switch's enqueue returns an old job that is still
queued or running instead of adding one (Copilot on PR 44, finding 2). The switch therefore re-points a **queued** `tag` job of
the recording to the new transcript in its transaction. A **running** one, finding its transcript no longer `done`, completes
and, in the same transaction, queues a `tag` job for the recording's current `done` transcript. Either way the new transcript
is tagged once. Locks keep the existing order (recording, then suggestions).

A re-transcribed recording that was already reviewed gets a new `pending` suggestion flagged `already reviewed as <category>`,
its assignment unchanged until the reviewer decides, as `vi tag --all` does today; bulk accept already skips such items
(round 1 Q2). Discarded recordings are not re-transcribed (D2), so they are never re-tagged.

### D5. Word timestamps before the switch

`group_tokens` starts a word only at `▁`, which the sherpa-onnx Parakeet tokens lack, so each segment's `words` is one entry.
The fix (start a word at a token beginning with a space or `▁`, keeping the joined text identical) lands in Phase 1 with a
real-model test of Fluid's token shape (`make test-slow`), before any live re-transcription (round 1 Q7). Existing transcripts
get correct words when they are re-transcribed.

### D6. Telemetry

`transcribe.job` gains `vi.transcript.replaced_version` (int, set only when the job supersedes a transcript) beside `stt.model`.
No text, as ADR-0016 requires; the supersede reason is not a span attribute. Tested with the in-memory exporter. The existing
`vi.stt.rtf` histogram, already split by `stt.model`, carries Fluid's speed.

### D7. Runtime and CI

- The worker image is about 2.7 GB larger than `vi-py`. It is built locally by `make images` (as `vi-worker:ci`), the stack
  targets and the throwaway stacks; Docker's layer cache keeps the model layer after the first build.
- CI: `docker-build`, `compose-smoke` and `e2e` (the heavy jobs, which run only for pull requests into `main`, pushes to `main`
  and manual runs) build the `worker` target with the `type=gha` cache in its own scope, so the model stage is downloaded from
  Hugging Face only on a cache miss. `trivy-image` and `license-check-image` cover `vi-worker`. The light jobs on other pull
  requests do not build images and so need no download.
- `make test-slow` and the `stt-real` workflow fetch the files with the same `deploy/fetch-model.py` into `VI_STT_CACHE`, keyed
  on a digest of `deploy/model-pins.json`; the int8 case is dropped (no fallback).
- The throwaway stack's `fetch-model` command and fresh-run's copy from the live `model-cache` volume are removed: the worker image
  carries the model.
- No worker memory limit and no memory measurement task (round 1 Q8).
- Egress: the worker never downloads at runtime any more; only the image build reaches `huggingface.co` and its CDN, plus
  `github.com` for the VAD file. `docs/security.md` says so.
- `ci-review` runs on the Dockerfile, Makefile and workflow diff.

### D8. Phases

Two milestones (round 1 Q11):

- **M1, build** on `phase/adopt-fluid-speech-pro/1`: D1 to D7, docs and ADR-0022, gated by `make pre-pr`, the throwaway-stack
  targets and a re-transcription walkthrough on a throwaway stack with the fake engine set to two model identities, plus one
  real-model transcription on a throwaway stack. Nothing touches the live stack.
- **M2, adoption** on `phase/adopt-fluid-speech-pro/2`: with the user's go-ahead, `pg_dump` of the live database, the live stack
  rebuilt on the merged M1 code, `vi transcribe --outdated` (run like the processing of one large transfer batch, round 1 Q9),
  tagging, and the gate (the user reviews the re-tagged notes in normal use, not as part of the gate, row 49). The change close-out deletes `comparisons/01a20aec…/` after
  the user confirms (round 2 Q3).

### D9. Worker status through the database

The api and the worker never talk to each other directly: both talk to Postgres, the worker through the job queue (ADR-0001),
and Docker's healthcheck reads a file inside the worker container. So the worker reports its state where the api can read it
(round 3 Q1, user, 2026-12-13, with a 5 min interval):

```mermaid
flowchart LR
    UI["ui: status page"] -->|"HTTP /api"| API["api (vi-py image)"]
    CLI["cli (vi-py image)"] -->|SQL| PG[("postgres")]
    API -->|SQL| PG
    W["worker (vi-worker image, model inside)"] -->|"SQL: claim jobs, write results"| PG
    W -->|"SQL: worker_status every 5 min"| PG
    DH["Docker healthcheck"] -.->|"reads /tmp/vi-worker-alive"| W
```

- **Table `worker_status`**, one row keyed `worker` (one worker service), upserted: `started_at`, `last_seen_at`, `stt_model_name`,
  `stt_model_version`, `stt_state` (`starting` while the engine is created, `ready`, `model_missing`, `config_error`; the fake
  engine reports `ready` with model `fake`). Migration `0008_worker_status`. No transcript text, no paths.
- **Worker:** writes the row at start, when 5 min have passed since its last write (checked on its existing 5 s tick) and at
  once when the engine state changes. A failed write is logged and retried on the next tick; it never stops the worker. The
  interval and the threshold below are constants in code (`WORKER_STATUS_INTERVAL_S = 300`, `WORKER_STALE_AFTER_S = 660`),
  the same on every install.
- **`/api/health`** returns `worker: {state, last_seen_at, stt_model_name, stt_model_version, stt_state}` with `state` = `ok` (seen
  within 11 min: two missed writes plus a minute's slack), `stale` (seen before, not within 11 min) or `never_seen`. A stopped
  worker shows within 11 min plus one page poll; a missing model shows at once, because a state change is written straight away. The HTTP status stays 503 only for the database, so a
  worker problem never fails the api's own healthcheck.
- **Status page:** a banner when `state` is not `ok` ("worker not running: new recordings wait in the queue") or `stt_state` is
  not `ready` ("worker cannot transcribe: {stt_state}"), polled with `GET /stats` on the page's existing schedule (`UI_POLL_S`, or 30 s when idle). Nothing shows when all is well.

```mermaid
sequenceDiagram
    participant W as worker
    participant PG as postgres (worker_status)
    participant A as api
    participant U as status page
    W->>PG: on start: model identity, stt_state starting
    W->>PG: engine created: stt_state ready (or model_missing)
    loop every 5 min
        W->>PG: last_seen_at
    end
    U->>A: GET /api/health (page refresh)
    A->>PG: read worker_status
    A-->>U: worker state ok / stale / never_seen, model, stt_state
    U->>U: banner when not ok or not ready
```

### Re-transcription flow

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
    W->>W: Fluid recognizer from the image, VAD chunks
    W->>FS: copy old files to _superseded/id.vN
    W->>FS: write id.md and id.json
    W->>Q: old row superseded with reason, new row done, queue tag job (one commit)
    Q->>T: claim tag job
    T->>T: classify the new transcript
    T->>T: transcript still done? store suggestion, supersede the note's other pending suggestions
```

## Risks / Trade-offs

- [Crash between the file writes and the commit leaves `<id>.md` holding text the database does not point at] → the same window
  as today's `_finish`. The original stays in `_superseded/` (never overwritten, D3 step 2), and re-running `vi transcribe
  --outdated` repeats the job because the database still records the old transcript as current. A runbook note says how to
  spot it.
- [A 2.7 GB image layer: build time, disk, and CI cache space] → the layer sits before the OS-refresh layer and in its own
  `type=gha` scope; heavy CI jobs run only for pull requests into `main`; local rebuilds reuse the layer.
- [Hugging Face unreachable or the commit removed] → the image build fails with the file named; an image already built keeps
  working. The pinned hashes stop a changed file from being baked in silently.
- [No fallback model] → user's choice (round 1 Q6). A problem with Fluid during the live rollout is rolled back: revert the code
  and restore the pre-switch backup of the database and `transcriptions/` (row 42). After the switch is accepted it is fixed
  forward with another pinned model and `vi transcribe --outdated`. The existing backup and restore procedure stays the
  disaster recovery (round 4 Q1).
- [Re-tagging changes the suggestion on reviewed notes and the queue grows by the corpus size] → assignments never change
  without a decision; bulk accept skips them; the corpus is dozens of notes.
- [CC-BY-4.0 attribution] → `NOTICE` and `docs/licensing.md` name FluidVoice-Labs, the repository, the revision and the licence;
  the image carries `NOTICE`; transcript front matter names the model in `model`.
- [`vi compare sample` finds no eligible recording after the switch] → runbook and backlog (round 1 Q10); archived runs and
  `vi compare signals` are unaffected.

## Migration Plan

Schema: migration `0007_transcript_supersede_reason` (D3), applied by the `migrate` service as usual. Rollout is M2:

1. The user's go-ahead for the live run. With `api` and `worker` stopped and the host's transfer units paused, so nothing writes
   between the two copies (Copilot on PR 44, finding 8): `pg_dump` into `backups/` (the documented manual procedure) and a copy
   of `transcriptions/`, noted in the gate record; a restore check of the dump into a throwaway database. No separate assignment or cohort
   snapshot (row 44): the live checks compare assignments with the latest review and work out the cohort from the API after
   the switch. A transfer never replaces a transcript,
   so this is the one step a normal batch does not need.
2. The user sets `STT_MODEL` in `.env` to the new value; rebuild and restart the live stack on the merged M1 code
   (`docker-stack`); the transfer units stay paused until the switch is accepted or rolled back (row 43); `migrate` applies
   0007 and 0008; `/api/health` shows the worker `ready` with the
   Fluid identity before anything is queued.
3. `vi transcribe --outdated`; the worker works through the queue as after a large transfer.
4. Tag jobs run from the chain. The run is done when every recording of the cohort has a current transcript with a completed
   tag job for it; a failed or still-queued job blocks the gate until it is retried or the user accepts it (finding 6). The
   user reviews the re-tagged notes in normal use; that review is not part of the gate (row 49).
5. At the change close-out, with the user's confirmation, `comparisons/01a20aec-40bc-7516-a185-2815ba87a6ae/` is deleted. The
   committed aggregate (`docs/evaluations/transcription/README.md` and the archived change's `results/01a20aec….md`) stays; the
   full `report.md` with transcript excerpts and the review audio clips go with the folder.

Rollback (row 42): until the switch is accepted, revert the code and restore the backup of step 1 (database and
`transcriptions/`), with the recorder trigger paused from the backup until acceptance; the runbook, "Re-transcribing after a
model change", step 7, has the commands. Reverting the code alone would keep the transcripts Fluid wrote, since the old code
cannot replace a `done` transcript (Copilot on PR 44, finding 3). After acceptance, problems are fixed forward.

## Resolved decisions

| # | Decision | Source |
| --- | --- | --- |
| 1 | Re-transcription is started from the CLI only: `vi transcribe --outdated` and `--recording ID` for an outdated transcript; discarded recordings are skipped. | round 1 Q1 (user, 2026-12-12) |
| 2 | Every re-transcribed note is re-tagged through the chain; a reviewed note comes back flagged "already reviewed", assignment unchanged until the reviewer decides. | round 1 Q2 (user, 2026-12-12) |
| 3 | A note's other pending suggestions are superseded when its new suggestion is stored, across all its transcripts. Test: `test_the_new_suggestion_supersedes_a_pending_one_of_an_older_transcript`. | round 1 Q3 (user, 2026-12-12) |
| 4 | Replaced transcript files move to `transcriptions/_superseded/<id>.v<N>.md` and `.json` and are kept; the row stores the new paths. A new column `supersede_reason` records why, set only on `superseded` rows, not exposed in the API or UI; existing backfill rows are filled by the migration. No "current path" column: the `done` row is the current one. Test: `test_the_switch_replaces_the_transcript_and_keeps_the_old_one`, `tests/db/test_migration_0007.py`. | round 1 Q4 (user, 2026-12-12); column shape agent, 2026-12-12 |
| 5 | The model ships in the worker image, fetched at build time at the pinned commit `fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581`; there is no runtime download. Test: `tests/test_compose_worker_image.py::test_the_dockerfile_puts_the_model_below_the_os_refresh_and_keeps_vi_py_model_free`. | round 1 Q5 (user, 2026-12-12) |
| 6 | No int8 fallback: the int8 v3 and v2 pins are removed from production; the compare tool keeps the int8 identity as a constant for its baseline. Test: `test_baseline_identity_is_the_int8_parakeet_the_baseline_was_made_with`. | round 1 Q6 (user, 2026-12-12) |
| 7 | The `words` bug is fixed in M1, with a real-model test, before any live re-transcription. | round 1 Q7 (user, 2026-12-12) |
| 8 | No worker memory limit and no measurement task in this change; limits stay with `harden-container-runtime`. | round 1 Q8 (user, 2026-12-12: "(b) if we think we need to do it"; not needed now, see round 2) |
| 9 | The live re-transcription runs all at once, like the processing of one large transfer batch, after a `pg_dump`. | round 1 Q9 (user, 2026-12-12) |
| 10 | No comparison re-run in this change; a backlog entry for a compare baseline that follows the production model. | round 1 Q10 (user's question answered in round 2; default applied) |
| 11 | Two milestones: M1 build with a throwaway-stack gate, M2 live adoption. | round 1 Q11 (user, 2026-12-12) |
| 12 | `STT_MODEL` value is the repository id `FluidVoice-Labs/fluid-speech-pro-onnx`, its only accepted value; `engine` stays `parakeet`; `model_version` is `rev:<first 16 hex of the commit>`. Test: `test_default_identity_is_fluid`. | agent, 2026-12-12 |
| 13 | `find_model_files` moves into `stt/model_files.py` and the compare engine imports it. Test: `tests/compare/test_engines.py::test_find_model_files*`. | agent, 2026-12-12 |
| 14 | "Current" means `(model_name, model_version)` equals the configured identity, from one shared helper; the worker's no-work rule uses it, so a duplicate job is harmless. Test: `test_a_duplicate_job_for_a_current_transcript_does_no_work`, `test_outdated_sweep`. | agent, 2026-12-12 |
| 15 | The switch commits the old row `superseded` before the new row `done` in one transaction, after copying the old files; any exception restores them. Test: `test_a_commit_failure_restores_the_files_and_the_tag_job`, `test_a_decode_failure_leaves_the_old_transcript_current_and_untouched`. | agent, 2026-12-12 |
| 16 | The tag worker re-reads its transcript after its share lock on the recording and stores nothing when it is no longer `done`. Test: `test_a_version_2_job_finishing_after_the_switch_stores_nothing_and_queues_version_3`. | agent, 2026-12-12 |
| 17 | `transcribe.job` carries `vi.transcript.replaced_version` when it supersedes a transcript. Test: `test_the_job_span_carries_the_replaced_version_and_no_text`. | agent, 2026-12-12 |
| 18 | Withdrawn by row 25: no `vi compare signals` run in this change. | agent, 2026-12-12; withdrawn 2026-12-12 |
| 19 | Build-time fetch: `deploy/fetch-model.py` (stdlib only) with `deploy/model-pins.json` (per-file size and sha256 at the commit); the build fails on a mismatch; the same script fills the slow-test cache. Test: `tests/test_fetch_model.py::test_changed_byte_fails_naming_file_and_leaves_nothing`, `test_the_code_pin_agrees_with_deploy_model_pins_json`. | agent, 2026-12-12 |
| 20 | The model layer sits before the OS-refresh layer; the `worker` target has its own `type=gha` cache scope; heavy CI jobs build it; `trivy-image` and `license-check-image` cover `vi-worker`. Test: `test_the_dockerfile_puts_the_model_below_the_os_refresh_and_keeps_vi_py_model_free`, `test_make_images_and_scans_cover_the_worker_image`. | agent, 2026-12-12 |
| 21 | A missing or wrong baked folder fails engine creation with the new error code `model_missing`, and jobs are deferred as for today's failed download; `model_download_failed` stays in the enum for rows that already hold it. Test: `tests/worker/test_engine_missing.py`. | agent, 2026-12-12 |
| 22 | The worker image is a separate `worker` target and image `vi-worker`; `api`, `migrate` and `cli` keep `vi-py`. Test: `test_the_worker_alone_builds_the_worker_target`. | round 2 Q1 (user, 2026-12-12) |
| 23 | `/api/health` drops `stt_model_cached`; what replaces it is row 26. Test: `tests/api/test_api_system.py::test_health_ok`. | round 2 Q2 (user's question answered in round 3) |
| 24 | `comparisons/01a20aec…/` is deleted at the change close-out after the user confirms; the committed aggregate stays. | round 2 Q3 (user, 2026-12-12) |
| 25 | No before-and-after `vi compare signals` run; the `downstream-signals` capability stays as built for later use. | round 2 Q4 (user, 2026-12-12) |
| 26 | The worker writes its status (start time, last seen, model identity, STT state) to a one-row table every 5 min and at once on a state change; `/api/health` reports it as `worker`; the status page shows a banner when the worker is not seen for 11 min, was never seen, or cannot transcribe. Test: `test_a_state_change_is_written_at_once`, `test_nothing_is_written_between_ticks*`. | round 3 Q1 (user, 2026-12-13: option (a) with a longer interval, "e.g., 5 mins instead of 15 s") |
| 27 | `worker_status` is one row keyed `worker`, upserted; migration `0008_worker_status`; STT states `ready`, `starting`, `model_missing`, `config_error`; `/api/health` keeps 503 for the database only, a worker problem never fails the api's own healthcheck. Test: `test_health_db_error`, `test_a_worker_that_cannot_transcribe_is_seen_ok_with_its_state`. | agent, 2026-12-12 |
| 28 | Stale after 11 min (two missed 5 min writes plus 60 s slack); interval and threshold are code constants, not settings; the e2e test backdates the row on its throwaway stack instead of waiting. Test: `test_constants_are_the_planned_values`, `test_worker_seen_within_the_threshold_is_ok`. | agent, 2026-12-13 |
| 29 | The switch's `_superseded` copies are written through a temporary name and never overwrite an existing copy, which must name the old row's model in its front matter; the new files are renamed into place. Test: `test_a_kill_after_the_rename_and_before_the_commit_is_completed_by_the_retry`, `test_an_existing_copy_naming_another_model_fails_and_touches_nothing`. | agent, 2026-12-13 (Copilot on PR 44, finding 1) |
| 30 | The switch re-points a queued `tag` job of the recording to the new transcript; a running one for a replaced transcript completes and queues one for the current `done` transcript. Test: `test_the_switch_replaces_the_transcript_and_keeps_the_old_one`, `test_a_queued_version_2_job_re_pointed_by_the_switch_tags_version_3_once`. | agent, 2026-12-13 (finding 2) |
| 31 | `.env.example` carries the new `STT_MODEL`; the old value gives `stt_state = config_error`; M2 has the user update `.env` and checks `/api/health` before queueing. Test: `test_the_old_stt_model_gives_config_error_and_defers_with_transcribe_error`, `test_env_example_names_the_new_model`. | agent, 2026-12-13 (finding 4) |
| 32 | Readers of transcript files take `FOR SHARE` on the recording row first, so they never see a switch half done. Test: `tests/api/test_api_switch_readers.py`. | agent, 2026-12-13 (finding 5) |
| 33 | M2's backup runs with `api`, `worker` and the transfer units stopped, is restore-checked on a throwaway database, and snapshots assignments and the cohort (ids only, withdrawn by row 44); the live checks are scoped to that cohort and compare assignments per recording; the run is done when every cohort recording's current transcript has a completed tag job. | agent, 2026-12-13 (findings 6 to 8) |
| 34 | The CI requirement states the tiers (light jobs on pull requests, heavy jobs for `main` and manual runs); the specs name `GET /api/health`. | agent, 2026-12-13 (findings 9, 10) |
| 35 | No rollback procedure beyond reverting the code: no restore drill, no kept images or volume for it; the existing backup and restore procedure is the disaster recovery; problems are fixed forward. During the live rollout, superseded by row 42. | round 4 Q1 (user, 2026-12-14: "Stop planning for extra rollbacks beyond just reverting the code") |
| 36 | The pin list holds seven recognizer files, not five: at the pinned commit `decoder.onnx` and `joiner.onnx` are small graphs whose weights are external (`decoder.onnx.data`, `joiner.onnx.data`), as the encoder's are; the comparison fetched the whole snapshot and so never showed it. Sizes and LFS sha256 from the repository's metadata; `vocab.txt` is not an LFS file, so its sha256 is computed from the bytes served at the commit (size as in the metadata). The `model_missing` check requires all seven. Test: `test_find_model_files_fluid_needs_the_decoder_and_joiner_weights`, `tests/test_fetch_model.py::test_committed_pins_validate`. | agent, 2026-12-13 (task 1.1) |
| 37 | The fake engine's identity comes from the fixture file (`model_name`, `model_version`, defaults `fake` and `0`); `configured_identity` reads the same file, so a throwaway stack switches identity by rewriting it and restarting the worker. Test: `test_fixture_engine_info_uses_the_fixture_identity`, `test_configured_identity_*`. | agent, 2026-12-13 |
| 38 | The configured identity is the baked pin whatever `STT_MODEL` says; only the worker refuses another `STT_MODEL` (`config_error`), so the CLI and api never call Fluid transcripts outdated on an old `.env`. Test: `test_configured_identity_*`, `test_the_old_stt_model_gives_config_error_and_defers_with_transcribe_error`. | agent, 2026-12-13 |
| 39 | `vi transcribe --outdated` also queues a recording whose last `transcribe` job failed (a new job) and prints the skipped counts only when above 0; `--recording` for a discarded recording exits 2 only when it already has a `done` transcript (a first transcription still runs, as before). Test: `tests/worker/test_commands.py` `--outdated` tests. | agent, 2026-12-13 |
| 40 | The status page shows both banner lines when both apply, not-running first, in one `role="status"` region; a failed health fetch (503, `worker` null) shows no worker banner. Test: `ui/src/pages/StatusPage.test.tsx` "worker banner". | agent, 2026-12-13 |
| 41 | A job deferred for `model_missing` stores a fixed message, never the exception text, so no path reaches `jobs.last_error`; the status row's identity is null if `configured_identity` fails. Test: `tests/worker/test_engine_missing.py`. | agent, 2026-12-13 |
| 42 | A rollback during the live rollout (before the user accepts the switch) reverts the code **and** restores the pre-switch backup: the database dump and the copy of `transcriptions/` taken in runbook step 2 (task 8.1). It loses everything after the backup, so the recorder trigger stays paused from the backup until the switch is accepted or rolled back. Runbook steps are titled, with one full command per bullet and the commentary under it. A runbook procedure, no code. The general disaster-recovery process is out of scope: the stub change `add-disaster-recovery` (stub on this branch). | UAT M1 step 2 (user, 2026-12-14: "Should we not also revert to this backup in step 7 if we need to roll back the model during the live rollout"); confirmed 2026-12-14: "keep runbook step 7 as code rollback + restore to the db snapshot we take in step 2"; trigger pause until acceptance confirmed in row 43 |
| 43 | The recorder trigger stays paused from the pre-switch backup (runbook step 2, task 8.1) until the switch is accepted (step 8) or rolled back (step 7), so a rollback restore loses no transfer; the user does not plug in the recorder meanwhile. A runbook procedure, no code. | round 5 Q1 (user, 2026-12-14: "(a) I just won't plug in the recorded while we're making the switch") |
| 44 | The switch runs in place on the live stack (`voiceintake`, `pgdata`), not on a cloned stack; the tested step-2 backup is the rollback. Task 8.1 takes no assignment or cohort snapshot: "assignments unchanged by the switch" is `test_assignment_equals_the_latest_review` (every assignment equals its latest review), and the cohort (non-discarded `verified` or `archived` recordings) is read from the API at test time, so the user may review re-tagged notes as soon as they are tagged. Test: `tests/live/test_live_tagging.py::test_assignment_equals_the_latest_review`, `tests/live/test_live_transcripts.py::test_all_done_transcripts_use_the_configured_model`. | M2 start (user, 2026-12-15: "keep in place switch of live stack. Drop 8.1 --> rely on latest review check") |
| 45 | The M2 live suite runs from the phase worktree, pointed at the main checkout (`VI_LIVE_DATA_ROOT`, `VI_LIVE_COMPOSE_FILES`, `VI_LIVE_COMPOSE_ENV_FILES` by path, never read): read-only, it starts and stops nothing; a stated exception to "the worktree never runs the live project" (phase-lifecycle section 2), recorded in the gate record. | M2 start (user, 2026-12-15: option (a)) |
| 46 | The 8.4 checks are written before the switch, run on a throwaway stack after the walkthrough's fake-identity switch, and run read-only on the live stack before the switch as a baseline. The `supersede_reason` check reads the database through one read-only `psql` query in the `postgres` container and prints transcript ids only. | agent, 2026-12-15 |
| 47 | The recorder trigger is paused with `systemctl --user disable --now voiceintake-transfer.path` (runbook step 2) and resumed with `enable --now` (steps 7 and 8). A plain `stop` was undone during M2 when a new login restarted the user's systemd manager and started the enabled unit (no transfer ran; it was disabled at once). No test: a host unit, checked in the gate record. | M2 switch (agent, 2026-12-15) |
| 48 | `test_recording_already_transcribed_exits_2` runs `vi transcribe --recording` only on a done transcript made by the identity the cli image's own `vi transcribe` uses (probed in the cli container; only an `ImportError` of `configured_identity` there counts as code from before model switches, any other probe failure skips) and skips when there is none. Before the fix the M2 pre-queue run queued one outdated recording on the live stack; the test is `test_recording_already_transcribed_exits_2` itself. | M2 switch (agent, 2026-12-15) |
| 49 | Gate M2 does not include reviewing the re-tagged notes: the UAT asks only for a read of a few Fluid transcripts and the sign-off; the 25 pending suggestions wait in the review queue for the user's review in normal use. | M2 UAT (user, 2026-12-16: "we're not reviewing tags as part of the gate") |

Rows that state how code behaves gain the name of their test in the commit that implements them (round 5 F2).

## Open Questions

- The exact sizes and sha256 of the Fluid files are read from the repository's LFS metadata at the pinned revision in task 1.1,
  not invented here.
