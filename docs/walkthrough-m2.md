# Milestone 2 walkthrough: transcription

A user script for trying out what milestone 2 delivers: the worker that transcribes recordings locally with Parakeet, the transcript
files, the status and detail pages that show them, and the `vi transcribe` command. Run it top to bottom; every step says what you
should see. It assumes the stack, the backfill and the transfer from [walkthrough-m1](walkthrough-m1.md) are done, so 15 `transcribe`
jobs are queued (11 backfilled recordings and 4 transferred ones). Record what you find in
`openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/questions/uat-m2.md`.

Nothing in this walkthrough deletes anything. Transcription reads the audio in `raw-data/` and writes only to `transcriptions/` and
the database. Never run `docker compose ... down -v`: it drops the database volume (and the queued jobs with it).

## 0. Prerequisites

- The M1 stack from walkthrough-m1 (same `.env`), at the M2 code.
- Network access for the image build: `make compose-up` builds the worker image, which fetches the speech model (about 2.7 GB, pinned) from Hugging Face once and then keeps it in Docker's layer cache. The running worker needs no network for the model.
- Disk space for the worker image (about 2.7 GB larger than the others) and CPU time: with `TRANSCRIBE_CONCURRENCY=1` the
  recordings are processed one after the other.

## 1. Rebuild and restart the stack

```bash
make compose-up       # = docker compose -f deploy/compose.yaml --env-file .env up -d --build --wait
docker compose -f deploy/compose.yaml --env-file .env ps -a
```

Expect `migrate` exited with code 0 and `postgres`, `api`, `worker`, `ui`, `otel-collector` running. Data and queued jobs are kept
(`up` does not touch volumes).

```bash
curl -s http://127.0.0.1:8000/api/health; echo
```

Expect `"worker":{"state":"ok",...,"stt_model_name":"FluidVoice-Labs/fluid-speech-pro-onnx","stt_model_version":"rev:fa588e9f87f1b9ad","stt_state":"ready"}`. Right after the start `stt_state` may read `starting` while the worker loads the model, which lives inside the worker image; follow it with `docker compose -f deploy/compose.yaml --env-file .env logs -f worker`. If it reads `model_missing` or `config_error` instead, see the table at the end.

## 2. Watch the queued jobs run

Open <http://127.0.0.1:8080/>. The registered recordings (15 at M1, more as new ones are transferred) go through the stage `transcribing`, one at a time, then `tagging`: each finished
transcript queues a `tag` job. Milestone 2 has no tagger, so `tagging` there means "transcribed, waiting for the tagger" (round 8 Q5):
the `tagging` count card goes up with each finished transcript and the `transcribed` card stays at 0. From milestone 3 the worker runs
those jobs (with `ANTHROPIC_API_KEY` set; without it they fail `auth_error`, see the runbook section "Tagging and review"), so recordings
move on to `tagged`. When all are done:

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi status
ls transcriptions/
```

Expect `tagging` equal to the number of recordings processed. `transcriptions/` holds `<recording_id>.md` and
`<recording_id>.json` per recording, plus `_superseded/` from the backfill.

Open a recording with the "detail" link in its row. The detail page has a transcript panel with:

- the transcript segments with their timestamps,
- the engine, model and model version, and the language (a dash: Parakeet reports none, round 8 Q1),
- the real-time factor (RTF), and
- a link to the raw markdown file.

`tag` jobs are queued after each transcript. At milestone 2 nothing consumes them and they stay `queued`; from milestone 3 the worker does.

## 3. Check the quality and the speed

- RTF: every transcript must show RTF below 1.0 (transcription faster than real time). Note the value per recording in the UAT file.
- Quality against `small.en` and other engines is not part of this walkthrough: it is the change `compare-transcription-models`. The
  superseded `small.en` v1 of `261109_1647` stays in `transcriptions/_superseded/<recording_id>.v1.md` for it.
- Read a few transcripts in the UI for obvious problems (cut-off sentences, repeated text, missing sections).

## 4. Sweep and retry with the CLI

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transcribe --pending
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transcribe --recording <recording_id>
```

- `--pending` queues a `transcribe` job for every recording that has no `transcribe` job at all. Recordings whose job `failed` are
  skipped and reported ("skipped N failed recording(s); retry each with --recording ID"), round 8 Q3. With everything done it
  prints "queued 0 recording(s) for transcription".
- `--recording <id>` on a recording that already has a `done` transcript is refused with a message that it is already transcribed and
  exit code 2. Nothing is changed.
- For a recording whose transcript `failed`, `--recording <id>` queues it again (the Retry button on the Status page does the same).

## 5. Telemetry

`make test-live` runs the read-only checks of steps 2 to 5 against the running stack (files, front matter, RTF, CLI exit codes,
span tree per transcript, metrics, Jaeger when it is up) and `make e2e` opens every detail page in Chrome and compares it with the
front matter. The checks below are what they automate.

- `grep -c transcribe.job logs/otel/traces.jsonl` is at least the number of recordings processed.
- Jaeger (start it before the work you want to see, see walkthrough-m1 step 5): `docker compose -f deploy/compose.yaml --env-file .env
  --profile tracing up -d`, then submit a recording again or use a newly transferred one, open <http://127.0.0.1:16686/> and pick
  the worker service. A `transcribe.job` trace has the child spans `stt.decode`, `stt.vad` and `stt.recognize`.
- Metrics in `logs/otel/metrics.jsonl`: `vi.stt.rtf` (per recording) and `vi.stt.audio_seconds` (total audio transcribed).

## 6. Shut down

```bash
make compose-down     # keeps the database volume
```

## Where to look when something is off

| Symptom | Look at |
| --- | --- |
| `worker.stt_state` is `model_missing` (the Status page shows "worker cannot transcribe") | the model folder in the worker image is missing or incomplete; rebuild the image (`make compose-up`). Jobs wait with `model_missing` without using up attempts and resume on their own once the worker is rebuilt |
| recording `failed` with `decode_error` | the audio file is corrupt or not decodable; check it plays (audio link on the detail page). Retrying does not help; re-transfer or replace the file |
| recording `failed` with `io_error` | the raw audio file was missing or unreadable on every attempt (the job retries with backoff up to `JOB_MAX_ATTEMPTS`); check `raw-data/` is mounted and readable, then Retry |
| jobs stay `queued` with `transcribe_error` and "engine configuration error"; `worker.stt_state` is `config_error` | `STT_ENGINE` or `STT_MODEL` names something the image does not hold (an old `.env` still says `nvidia/parakeet-tdt-0.6b-v3`); set `STT_MODEL=FluidVoice-Labs/fluid-speech-pro-onnx` in your `.env` and restart the worker. Jobs wait without using up attempts |
| recording `failed` with `lease_expired` | the worker died mid-job; the reaper requeues it after the lease runs out. If it keeps failing, check the worker logs and memory |
| worker `unhealthy` or restarting | `docker compose ... logs worker`; out-of-memory kills during a long recording |
| `tagging` count does not move | `docker compose ... ps` (is `worker` healthy?), the jobs on the Status page, `vi status` |
| `tag` jobs stay queued | expected at milestone 2; from milestone 3 see the runbook, "Tagging and review" |
| `vi transcribe --recording` exits 2 | the recording already has a `done` transcript; nothing to retry |
| Jaeger has no `transcribe.job` | the job ran before `--profile tracing` was up; see `logs/otel/traces.jsonl` |
