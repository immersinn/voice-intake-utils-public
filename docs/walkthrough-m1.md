# Milestone 1 walkthrough: transfer, status and transfers UI

A user script for trying out what milestone 1 delivers: the Compose stack, the backfill of your existing recordings, a transfer from
the recorder, and the admin pages. Run it top to bottom; every step says what you should see. Record what you find in
`openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/questions/uat-m1.md`.

Nothing in this walkthrough deletes anything. Files on the recorder are only ever moved into its `ARCHIVE/` folder, and files in
`raw-data/` are only renamed to their recording ID (the original name is kept in the database and in `raw-data/manifest.csv`).

## 0. Prerequisites

- Docker with Compose v2 (`docker compose version`).
- A `.env` in the repo root. Copy `.env.example` and set at least `POSTGRES_PASSWORD`. `ANTHROPIC_API_KEY` can stay empty in M1.
- The `logs/otel/` directory exists (it is git-kept). If Docker created it as root at some point, `sudo chown -R $USER logs`.

```bash
cp -n .env.example .env
$EDITOR .env          # set POSTGRES_PASSWORD
```

## 1. Bring the stack up

```bash
make compose-up       # = docker compose -f deploy/compose.yaml --env-file .env up -d --build --wait
docker compose -f deploy/compose.yaml --env-file .env ps -a
```

Expect: `postgres`, `api`, `worker`, `ui`, `otel-collector` running (the first four `healthy`), `migrate` exited with code 0, no
`jaeger` (it only starts with `--profile tracing`).

```bash
curl -s http://127.0.0.1:8000/api/health; echo
```

Expect `"db":"ok"` and `"llm_key_configured":false` (the key is empty), and a `worker` object: `"state":"ok"`, `"stt_model_name":"FluidVoice-Labs/fluid-speech-pro-onnx"`, `"stt_model_version":"rev:fa588e9f87f1b9ad"` and `"stt_state":"ready"` once the worker has started (the model is inside the worker image). For the first seconds `stt_state` may read `starting`, and `state` is `never_seen` before the worker's first write.

Open <http://127.0.0.1:8080/>. Expect the Status page with every count at 0 and an empty table.

The same checks, scripted: `make compose-smoke` (it also stops the stack and removes the volumes at the end, so run it before step 2
or not at all on a database you want to keep).

## 2. Backfill the recordings already in `raw-data/`

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi backfill raw-data
```

Expect a summary like `registered=11 skipped=0 transcripts_imported=1`. Then:

- `ls raw-data/` shows `<uuid>.mp3` names plus `manifest.csv`; `cat raw-data/manifest.csv` lists every recording with its original name.
- `transcriptions/_superseded/<uuid>.v1.md` holds the old `small.en` transcript of `261109_1647`.
- The Status page (<http://127.0.0.1:8080/>) shows 11 rows, transfer state `not_on_recorder`, stage `transferred`, and the
  `transferred` count card at 11. Each row has a working audio link and a detail link.
- Running the backfill a second time registers nothing (`registered=0 skipped=11`) and renames nothing.
- `git status` now shows `raw-data/manifest.csv` as untracked or modified. The project's private repository tracks it on purpose (the off-database copy of the ID to original-name mapping, ADR-0003) and commits it with `git add raw-data/manifest.csv` (for example as `chore(data): manifest after transfer`). It lists the original file names of your recordings, so don't commit it to a public repository. The audio next to it stays ignored.

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi status
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi archive-map
```

`vi status` prints the same counts as `GET /api/stats`; `vi archive-map` prints the ID to original-name mapping (`--csv` for the
manifest format).

## 3. Transfer from the recorder (manual)

Plug in the recorder and wait for it to mount at `/run/media/<user>/IC RECORDER`. Then:

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transfer --device "/run/media/$USER/IC RECORDER"
```

Expect a one-line summary: for the 11 recordings that are both on the device and already backfilled, `discovered=11 copied=0
duplicates=11 failed=0 archived=11 archive_failed=0 status=succeeded`, exit code 0. New recordings are copied, verified and queued
for transcription (the transcription itself arrives in milestone 2, so their stage stays `transferred`).

On the device: `REC_FILE/<folder>/` no longer holds those files; `ARCHIVE/` holds `<uuid>.mp3` for each. Nothing was deleted.

In the UI:

- Status page: the 11 rows now show transfer state `archived`; the `archive_pending` card is 0.
- Transfers page (<http://127.0.0.1:8080/transfers>): one run with the counts above; expand it to see the per-file outcomes
  (`duplicate` / `archived`) and links to each recording.
- Recording detail (click a row): original name, device path (`REC_FILE/.../261109_1647.mp3`), archive path (`ARCHIVE/<uuid>.mp3`),
  timeline, audio player.

Unplug, plug in again, run the same command: a new run with `discovered=0` and status `succeeded`.

Error paths worth trying on purpose (each is recoverable):

- Run the command twice at the same time: the second prints `run in progress` and exits 0.
- Make `ARCHIVE/` unwritable (or pull the recorder right after the copy): the recording stays `verified` with the transfer state
  `archive_pending` and the Status page says "archive pending – reconnect the recorder"; the next run retries the move.

## 4. Automatic transfer on plug-in (host trigger)

```bash
make host-install     # = bash deploy/install-host.sh
systemctl --user status voiceintake-transfer.path
```

Expect the path unit `active (waiting)`. The unit watches the mount directory (for example `/run/media/<user>/IC RECORDER`), not
`REC_FILE`, because inotify does not see the mount itself: udisks creates the empty directory, then mounts. The service then polls for
`REC_FILE` every `TRIGGER_POLL_S` for up to 30 s before it runs `vi transfer`. Plug in the recorder and watch with
`journalctl --user -u voiceintake-transfer.service -f`: the run starts within about 30 s and appears on the Transfers page with trigger
`auto`. While it stays plugged in, no second run starts (the journal shows the service waiting for the directory to disappear).
For a non-recorder volume with the same label, expect the journal line `REC_FILE not found under <mount> after 30 s`; the service then
exits 0 once the volume is unplugged. Unplug and plug in again: a new run (zero copies). `deploy/install-host.sh --uninstall` removes the units; the udev fallback
is described in `deploy/host/99-voiceintake.rules.example`.

If the installer warns that mount propagation is not `shared`, see the runbook's troubleshooting section.

## 5. Telemetry

- `ls logs/otel/`: `traces.jsonl`, `metrics.jsonl`, `logs.jsonl` written by the collector; `vi-cli-<pid>.jsonl` files appear only
  when the CLI could not reach the collector.
- `grep -c transfer.run logs/otel/traces.jsonl` is at least the number of runs you made.
- Jaeger: `docker compose -f deploy/compose.yaml --env-file .env --profile tracing up -d`, run another transfer, open
  <http://127.0.0.1:16686/> and pick service `vi-cli`. Set `JAEGER_URL=http://127.0.0.1:16686` in `.env` and restart the `api` service
  to get trace links on the Status page.
- Jaeger only shows spans sent while the `jaeger` container was running; the collector's `otlp/jaeger` exporter has no queue or retry (ADR-0011).
  Runs made before `--profile tracing` was up are only in `logs/otel/traces.jsonl`, so start `jaeger` before the runs you want to inspect.

## 6. Shut down

```bash
make compose-down     # keeps the database volume; `docker compose ... down -v` would drop it
```

`docker compose ... up -d` later brings everything back with the same recordings, runs and categories.

## Where to look when something is off

| Symptom | Look at |
| --- | --- |
| `migrate` exits non-zero | `docker compose ... logs migrate`; usually `POSTGRES_PASSWORD` missing in `.env` |
| `api` unhealthy | `docker compose ... logs api`; `GET /api/health` returns 503 when the database is unreachable |
| `vi transfer` says device not found | the mount path (spaces need quotes), `DEVICE_LABEL`, and that `REC_FILE/` exists on the volume |
| transfer runs but files are not archived | `archive_error` on the recording detail page; read-only or full device |
| no automatic run on plug-in | `systemctl --user status voiceintake-transfer.path`, `journalctl --user -u voiceintake-transfer.service`, mount propagation |
| trigger did not fire | `systemctl --user list-units 'voiceintake*'` and the journal (`journalctl --user -u voiceintake-transfer.service`); after pulling the trigger fix, re-run `make host-install` |
| Jaeger is empty for a run | the run happened before the `jaeger` container was up; see the runs in `logs/otel/traces.jsonl`, and start `--profile tracing` before the next run |
| `logs/otel/` stays empty | the collector container's logs; `logs/otel` must be writable by `HOST_UID` |
