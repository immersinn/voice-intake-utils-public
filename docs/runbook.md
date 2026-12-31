# Runbook

Operating the system. Setup, host trigger, backups and troubleshooting cover milestone 1; transcription (M2) and tagging, review and the Claude API key (M3) add their own sections and failure modes.

**How a procedure is laid out.** Each procedure has titled steps. A step holds one full command per bullet, and commentary (why, what to expect, what to do on failure) goes in sub-bullets under it, not in the command's line. Short numbered lists with one command per step, as in Setup below, are the older form and stay as they are until they are touched. Source: `adopt-fluid-speech-pro` design row 42 and round 9 F5.

## Setup

A guided tour of everything milestone 1 delivers is in [walkthrough-m1.md](walkthrough-m1.md). Short version:

1. Copy the example environment and set the password: `cp -n .env.example .env`, then edit `.env` and set `POSTGRES_PASSWORD` (`ANTHROPIC_API_KEY` can stay empty until you want tagging: with it blank every tag job fails `auth_error`, see Tagging and review). Check `TZ`, `DEVICE_LABEL`, `DEVICE_MOUNT_ROOT` and `HOST_UID`/`HOST_GID` (`id -u`, `id -g`) against your machine.
2. Make sure `logs/otel/` exists and is owned by you. It is git-kept; if Docker ever created it as root (for example by starting the collector before the directory existed), run `sudo chown -R $USER logs`. The collector runs as `HOST_UID:HOST_GID` and cannot write to a root-owned directory.
3. Build and start the stack: `make compose-up` (= `docker compose -f deploy/compose.yaml --env-file .env up -d --build --wait`). `migrate` runs first and exits 0; `api`, `worker`, `ui` and `postgres` become healthy; the collector has no in-container healthcheck. Always pass `--env-file .env` when calling `docker compose` by hand: Compose looks for the interpolation `.env` next to the compose file (`deploy/`), not in the repo root, and refuses to start without `POSTGRES_PASSWORD`.
4. Verify with `make compose-smoke` (cold start, health checks, restart keeps state). It runs as its own throwaway Compose project `voiceintake-smoke` on ports +11000 with a generated `.env`, and finishes with `down -v` of that project only, so it is safe next to a live stack and never reads your `.env` or data. On a live stack use `curl -s http://127.0.0.1:8000/api/health` and open <http://127.0.0.1:8080/>.
5. Stop with `make compose-down` (keeps volumes). Tracing: add `--profile tracing` to bring up Jaeger on <http://127.0.0.1:16686/> and set `JAEGER_URL=http://127.0.0.1:16686` in `.env` (then restart `api`) for trace links in the UI.

Run a one-shot command with `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi <command>`; the commands are listed in `docs/interfaces.md`. Existing recordings in `raw-data/` are imported once with `vi backfill raw-data`.

## Host trigger

Installs the systemd user units that start a transfer when the recorder is plugged in (design in `docs/architecture/physical.md`, ADR-0002).

1. Preview, then install: `bash deploy/install-host.sh --dry-run`, then `make host-install` (= `bash deploy/install-host.sh`). The installer reads `DEVICE_MOUNT_ROOT`, `DEVICE_LABEL` and `TRIGGER_POLL_S` from `.env`, writes `voiceintake-transfer.path` and `.service` to `~/.config/systemd/user/`, reloads systemd and enables the path unit. The poll interval is baked into the service file, so rerun the installer after changing any of those three keys.
2. Verify mount propagation. The installer warns when the host mount propagation of `DEVICE_MOUNT_ROOT` is not `shared`; check yourself with `findmnt -n -o PROPAGATION --target /run/media/$USER`. If it is `private`, a recorder mounted after the `cli` container starts is invisible to it; fix with `sudo mount --make-rshared /` (it does not persist across reboots; add it to a boot unit if needed).
3. Check the path unit: `systemctl --user status voiceintake-transfer.path` should be `active (waiting)`. The unit watches the mount directory (`<MOUNT>`, for example `/run/media/<user>/IC RECORDER`), not `<MOUNT>/REC_FILE`, because inotify does not see mount events (udisks creates the empty directory, then mounts). The service polls for `REC_FILE` every `TRIGGER_POLL_S` for up to 30 s before `vi transfer`; if it never appears it logs `REC_FILE not found under <mount> after 30 s` and exits 0 once the device is unplugged. Plug in the recorder: within about 30 s a run with trigger `auto` appears on the Transfers page and `journalctl --user -u voiceintake-transfer.service -f` shows it.
4. Test that it does not re-fire while plugged in: after the first run finishes the service stays `active (running)` (waiting for unplug) and no second run appears on the Transfers page, however long you wait. Unplug and plug in again to get a new run (with zero new files).
5. Remove with `bash deploy/install-host.sh --uninstall` (disables and stops both units, deletes the files). Use `--dry-run` with it to preview.
6. Fallback if the `.path` unit proves flaky: `deploy/host/99-voiceintake.rules.example` is a commented udev rule that starts the service on device add. It fires before udisks has mounted the volume, so the service must first wait for the mount point; it is not installed by the script. See ADR-0002.

The units run `vi transfer` through Docker as your user, so your user must be able to run `docker compose`, and the `.env` must be in the repository directory (the unit's `WorkingDirectory`).

## Tagging and review

Tagging runs in the `worker` (`tag-N` threads); each transcribed recording queues its own `tag` job, and the `vi tag` command queues more. Suggestions appear on `/review` at <http://127.0.0.1:8080/review>, categories are managed on `/categories`. Only the first `TAG_N_CHARS` characters of a transcript, the category list and the folder name go to the Claude API.

1. **Set the key.** Put your key in `.env` as `ANTHROPIC_API_KEY=...` (the file is git-ignored; never commit it, and never paste a key into a command line that lands in shell history). The worker reads it at start, and Compose passes `.env` to a container only when it is created, so recreate the worker, and the api whose health check reports the key: `docker compose -f deploy/compose.yaml --env-file .env up -d --force-recreate api worker`. `curl -s http://127.0.0.1:8000/api/health` then shows `llm_key_configured: true`; that only says the key is not blank, a wrong key shows up as `auth_error` on the first job.
2. **Queue work.** `vi tag --pending` queues every transcript that has no tag job and no pending suggestion (the sweep for anything the chain missed). `vi tag --transcript ID` queues or retries one transcript. `vi tag --all` re-tags every non-discarded transcript, which sends every transcript excerpt to the API again and costs tokens; add `--pending-only` to leave recordings that already have a category alone. `vi tag --all` leaves assignments untouched: a recording that was already reviewed gets a new suggestion flagged "already reviewed" and keeps its category until you decide. The commands only queue; the Status page moves each recording from `tagging` to `tagged`.
3. **Recover after a missing or wrong key.** Jobs that ran without a usable key are `failed` with `auth_error` (they are not retried). Fix `.env`, recreate the worker, then use Retry on the Status page for one recording, or `vi tag --all --pending-only` to queue every failed one again (it also re-tags unassigned recordings that already have a pending suggestion, which supersedes it and costs tokens).
4. **After editing a category** the Categories page says how many pending suggestions are flagged; the Review page shows them with a re-tag button and "re-tag all flagged". Nothing re-tags automatically.
5. **Check the classifier against the real API** with one call, outside `make check`: export the key and run `make test-llm` (pytest marker `llm`, `tests/live/test_live_llm_smoke.py`; it fails at once if `ANTHROPIC_API_KEY` is empty). In GitHub, Actions, `llm-live`, Run workflow does the same with the `ANTHROPIC_API_KEY` repository secret; the workflow is dispatchable once its file is on `main`.

## Backups and restore

The database holds the only copy of the recording ID to original name mapping, the transfer ledger and (later) the review decisions, and the `raw-data/` files are named by ID, so back up both. Scheduled backups arrive with the follow-up change `add-db-backup`; until then do it by hand.

- **Dump the database** through the postgres container (the host needs no client): `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backups/voiceintake-$(date +%F).sql`. `backups/` is git-kept and its contents are ignored.
- **Restore** into a fresh database (the dump contains the schema and the `alembic_version` row, so do not run `migrate` first): `docker compose -f deploy/compose.yaml --env-file .env down -v` (this drops the database volume), `... up -d --wait postgres`, `... exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backups/<file>.sql`, then `make compose-up` (`migrate` finds the database already at head) and check `vi status`. Restore `raw-data/` from your own copy of the directory; the database and `raw-data/` must come from the same moment.
- **Off-database name mapping:** `raw-data/manifest.csv` is rewritten after every transfer run and backfill (columns `recording_id, sha256, original_name, device_path, archive_path, recorded_at, origin`) and is the one tracked data file. In a private repository (never in a public one or a fork of it), commit it after a backfill or transfer (`git add raw-data/manifest.csv`, for example `chore(data): manifest after transfer`); it lists original file names only, the audio stays ignored. `vi archive-map` prints the same mapping from the database and `vi archive-map --csv` prints exactly the manifest format, so you can regenerate or diff it: `docker compose ... run --rm cli vi archive-map --csv | diff - raw-data/manifest.csv`.
- **Restoring original names** (for example to hand the files to another tool): for each manifest row, copy `raw-data/<recording_id>.<ext>` to `<original_name>`, for example `tail -n +2 raw-data/manifest.csv | while IFS=, read -r id sha name rest; do cp "raw-data/$id."* "restored/$name"; done` (names that contain commas need a real CSV parser). Files on the recorder are only ever moved into `ARCHIVE/` as `<recording_id>.<ext>`, so the same mapping restores those names. The sha256 column lets you verify a restored file.

## Re-transcribing after a model change

ADR-0022 adopted `fluid-speech-pro`. A `done` transcript is **current** when its model name and version equal the configured model's (what `GET /api/health` shows as `worker.stt_model_name` and `stt_model_version`) and **outdated** otherwise. Nothing re-transcribes on its own: you move the stack to the new model and start it from the CLI. Run every command from the repository root. The commands name this switch's branch, `spec/adopt-fluid-speech-pro`; a later model change uses its own spec branch in their place.

### 1. Check the active stack

- `git switch main && git pull --ff-only && git status --short`
  - The checkout must be on `main` with nothing listed: the rollback in step 7 returns to this commit.
- `make compose-up`
  - Builds and starts the stack from that checkout, so the stack runs exactly the commit step 2 saves. If it already did, every layer is reused and nothing changes.
- `git rev-parse --short HEAD`
  - The commit the stack runs now.
- `curl -s http://127.0.0.1:8000/api/health`
  - Every component must be healthy before you start. Fix anything that is not first (Troubleshooting, below).
- `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi status`
  - No active jobs and no failed recordings you have not dealt with. A queue that is still busy would be cut off by step 2.

### 2. Back up before the switch

- `ls -d backups/pre-switch*`
  - Must print "No such file or directory". If it lists anything, an earlier switch left its backup: move all of it to its own folder first (`mkdir backups/<date>-switch && mv backups/pre-switch* backups/<date>-switch/`), so the commands below never mix two backups or write into an old one.
- `systemctl --user disable --now voiceintake-transfer.path`
  - Pauses the recorder trigger, so no transfer runs during the switch. `disable` keeps it paused across a reboot or a new login, which start an enabled unit again (a plain `stop` came undone that way during the M2 switch). It stays paused until step 8 (accepted) or the end of step 7 (rolled back): a transfer after the backup would be lost by a rollback. Don't plug in the recorder until then.
- `docker compose -f deploy/compose.yaml --env-file .env stop api worker`
  - Nothing writes to the database or `transcriptions/` while you copy them.
- `git rev-parse HEAD > backups/pre-switch-commit.txt`
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backups/pre-switch.sql`
- `cp -a transcriptions backups/pre-switch-transcriptions`
  - The first bullet of this step made sure the folder does not exist: `cp -a` into an existing folder would not fail, it would nest the copy inside it.
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" restore_check'`
  - Restore check: a scratch database next to the live one, in the same container.
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d restore_check' < backups/pre-switch.sql`
  - Must finish without an error: a truncated or broken dump stops here, before anything is changed.
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'for d in "$POSTGRES_DB" restore_check; do psql -tA -U "$POSTGRES_USER" -d "$d" -c "SELECT (SELECT count(*) FROM recordings), (SELECT count(*) FROM transcripts), (SELECT count(*) FROM tag_suggestions)"; done'`
  - Prints two lines; they must be equal (the live database, then the restored one).
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" restore_check'`
- `diff -rq transcriptions backups/pre-switch-transcriptions && echo "transcriptions copied"`
  - The copy matches the folder.
- Note your current `STT_MODEL` line in `.env` (or that there is none); step 7 puts it back.

### 3. Switch to the new model

- `git switch spec/adopt-fluid-speech-pro && git pull --ff-only`
  - The change's spec branch, which carries the new model until step 8 merges it into `main`.
- In `.env`, set `STT_MODEL=FluidVoice-Labs/fluid-speech-pro-onnx`.
- `make compose-up`
  - Builds the images (the first `vi-worker` build fetches the 2.7 GB model, later builds reuse the layer), runs `migrate` (0007 and 0008) and starts the stack.
- `curl -s http://127.0.0.1:8000/api/health`
  - `worker.state` must be `ok`, `stt_state` `ready`, and `stt_model_name` / `stt_model_version` the new model's. Do not queue anything until it is.

### 4. Queue the re-transcription

- `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transcribe --outdated`
  - Queues one job for every `verified` or `archived`, non-discarded recording whose `done` transcript is outdated, and prints `queued N recording(s) for transcription`, plus the numbers skipped as discarded or as already queued when they are above 0. Discarded recordings are not re-transcribed.
  - It takes about a quarter of the audio's length in CPU time (24 recordings and an hour of audio: about 15 minutes). Each finished transcript queues its `tag` job.
- `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transcribe --recording <recording id>`
  - The same for one recording, for example to try one before the whole corpus.

### 5. Watch it finish

- `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi status`
  - Repeat until there are no active jobs. The Status page (<http://127.0.0.1:8080/>) shows the same per recording.
- What changes for each recording:
  - The old `.md` and `.json` move to `transcriptions/_superseded/<id>.v<N>.md` and `.json` (kept, never overwritten), and `transcriptions/<id>.md` and `.json` hold the new text.
  - The old transcript row becomes `superseded` with the reason `model switch: <old model> <old version> -> <new model> <new version>`.
  - The note is tagged again and is in the review queue once: its old pending suggestion is superseded. A note you already reviewed comes back flagged "already reviewed as <category>" and keeps its category until you decide; bulk accept skips those.

### 6. Fix failures and interrupted switches

- `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transcribe --outdated`
  - Run it again after fixing the cause: it re-queues every recording still outdated, failed ones included. Retry on the Status page does the same for one recording.
  - A failed re-transcription leaves the outdated transcript `done`; the recording shows stage `failed` with Retry.
  - If the worker or the host died between writing the new files and the commit, `transcriptions/<id>.md` holds the new text while the database still points at the old version. The original files are safe in `transcriptions/_superseded/`, and the next run keeps them and completes the switch.

### 7. Roll back in case of error

Use this while the switch is not yet accepted (before step 8), when the new model or the switch itself is wrong. It returns the database and `transcriptions/` to the backup of step 2: everything after that moment is lost, including review decisions made since. The old code cannot replace a `done` transcript, so reverting the code alone would keep what the new model wrote.

- `docker compose -f deploy/compose.yaml --env-file .env down`
  - Stops and removes the containers; keeps every volume.
- `docker volume rm voiceintake_pgdata`
  - Deletes the database volume, and only it: never `down -v`, which would also delete the comparison model cache.
- `git switch --detach "$(cat backups/pre-switch-commit.txt)"`
  - Back to the commit of step 1.
- In `.env`, put `STT_MODEL` back as it was before step 3 (remove the line if there was none).
- `docker compose -f deploy/compose.yaml --env-file .env up -d --wait postgres`
- `docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backups/pre-switch.sql`
  - The dump holds the schema and the `alembic_version` row, so `migrate` finds the database at the old head.
- `rm -rf transcriptions && cp -a backups/pre-switch-transcriptions transcriptions`
  - Replaces the folder with the backup copy, which removes `_superseded/` and the new model's files.
- `make compose-up`
  - The old worker downloads its model into the `model-cache` volume again only if that volume was removed.
- `curl -s http://127.0.0.1:8000/api/health && docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi status`
  - The old model, and the counts of step 1.
- `systemctl --user enable --now voiceintake-transfer.path`
  - Resumes the recorder trigger.

After the switch is accepted (step 8), a problem with the model is fixed forward instead: another pinned model, then step 4. Backups and restore (above) stays the recovery from a worse failure.

### 8. Accept the switch

- `systemctl --user enable --now voiceintake-transfer.path`
  - Resumes the recorder trigger paused in step 2.
- Then the change's close-out: the M2 UAT, the docs and the archive land on the spec branch first, and only then is the change approved into `main`. The stack keeps running the spec branch until then.
- `gh pr merge spec/adopt-fluid-speech-pro --squash`
  - Approve and merge the change at its close-out: the pull request from `spec/adopt-fluid-speech-pro` into `main`, squashed into one commit.
- `git fetch --prune && git switch main && git pull --ff-only`
  - The stack's checkout follows `main` from now on.
- `git diff --quiet origin/spec/adopt-fluid-speech-pro HEAD && echo "main matches the spec branch"`
  - The squash must have lost nothing: `main` now holds exactly the code the stack runs. If it does not print the line, stop and check before going on.
- `make compose-up`
  - Rebuilds from `main`; with the same code every image layer is reused and nothing changes in the running stack.
- `docker volume rm voiceintake_model-cache`
  - The old int8 model's volume; Compose no longer declares it. Removing it means step 7 can no longer run without a download, so do it only once the adoption is accepted.
- Keep `backups/pre-switch.sql` and `backups/pre-switch-transcriptions/` until you are sure; then delete them, or keep them as an ordinary backup (Backups and restore, above).
- `vi compare sample` hard-codes the int8 Parakeet baseline, so once every transcript is the new model's it finds no eligible recording; archived runs and `vi compare signals` are unaffected. A baseline that follows the production model is in `openspec/backlog.md`.

## Troubleshooting

Transcription runs in the `worker`, which carries the speech model in its image (about 2.7 GB, fetched at build time, no download at run time); `vi transcribe --pending` queues recordings the sweep missed and `vi transcribe --outdated` re-transcribes ones made by another model (Re-transcribing, below). Error codes are defined in `docs/data-model.md`; the Status page shows them per recording and the Transfers page per run and file. Commands below assume the `docker compose -f deploy/compose.yaml --env-file .env` prefix, written `dc`.

| Symptom | Meaning and fix |
| --- | --- |
| `vi transfer` prints `db_error: database unreachable` and exits 1 | Postgres is down or the password is wrong. The device was not touched. `dc ps`, `dc logs postgres`; start the stack with `make compose-up`. If it happens mid-run the run is `failed` with `db_error`; files finished before the error are kept, so rerun `vi transfer`. If the database was down for the end of the run too, the run row stays `running` and the next run marks it `aborted` with `stale_run`. |
| Run status `aborted` with `device_removed` | The recorder was unplugged or the card dropped (EIO/ENOENT-style errors with the mount gone) during the run. Nothing was deleted; the recording stays `failed` or `discovered`. Reconnect and run `vi transfer` again; the next run reuses the row (copy outcome `retried`). |
| Recording `failed` with `verify_mismatch` | The copy in `raw-data/` did not hash to the same value as the source; the bad copy was deleted and the device file is untouched. Rerun `vi transfer` (retry). If it repeats, suspect the card or cable. |
| Recording with transfer state `archive_pending` and error `archive_error` | The file was copied and verified but could not be moved into `ARCHIVE/` (read-only or full device, or the recorder was removed). Transcription proceeds regardless. Reconnect the recorder with space available and run `vi transfer`; the next run matches the hash and retries the move. |
| `stale_run` on a run | An earlier run was found still marked `running` when a new one took the device lock (it crashed or was killed); it was marked `aborted`. Informational. |
| `run in progress`, exit 0 | Another `vi transfer` holds the device's advisory lock (for example the host trigger). Wait for it to finish. If none is running, the lock is held by a dead session; it disappears when Postgres drops that connection (`dc restart postgres` as a last resort). |
| `migrate` exits non-zero | `dc logs migrate`. `database unreachable` usually means `POSTGRES_PASSWORD` is missing or empty in `.env` (note `.env` changes do not reach an already initialised `pgdata` volume: the password is set only when the volume is first created). |
| Compose says `set POSTGRES_PASSWORD in .env` | The `--env-file .env` argument is missing; Compose looked for `deploy/.env`. |
| `api` unhealthy; `GET /api/health` returns 503 | `db` is not `ok`; check `dc logs api postgres`. |
| No automatic run on plug-in | `systemctl --user status voiceintake-transfer.path`; `journalctl --user -u voiceintake-transfer.service`; confirm the mount is exactly `DEVICE_MOUNT_ROOT/DEVICE_LABEL` and contains `REC_FILE/`; `systemctl --user list-units 'voiceintake*'`; rerun `make host-install` after changing `.env` or pulling a trigger fix. The path unit watches the mount directory and the service waits up to 30 s for `REC_FILE`; `REC_FILE not found under <mount> after 30 s` in the journal means the volume is not a recorder. |
| Transfer runs but the recorder's files are not visible in the container (`device not found`, or `discovered=0`) | Mount propagation is not shared (see Host trigger step 2), or the container was started before the recorder was mounted on a host with private propagation. Fix propagation, or use `run --rm` for each transfer, which starts a fresh container. |
| `logs/otel/` is empty or the collector logs permission errors | The directory is owned by root or another user. `sudo chown -R $USER logs`, then `dc restart otel-collector`; make sure `HOST_UID`/`HOST_GID` in `.env` match `id`. |
| Collector warns repeatedly about the `jaeger` exporter | Expected without `--profile tracing`; the exporter is always configured and drops its data, while the JSONL files are unaffected. Start the profile or ignore. |
| Jaeger shows nothing for a run | Jaeger only shows spans sent while the `jaeger` container was running; the `otlp/jaeger` exporter has no queue or retry (ADR-0011). Earlier runs are only in `logs/otel/traces.jsonl`. Start `--profile tracing up -d jaeger` before the runs you want to inspect. |
| `vi-<service>-<pid>.jsonl` files in `logs/otel/` | That process could not reach the collector and wrote to a local file instead. It retries OTLP after 60 s and switches back on its own once the collector answers (one `OTLP export recovered` log line); no restart is needed. A file that keeps growing means the collector is still unreachable: check `dc logs otel-collector` and the `OTEL_EXPORTER_OTLP_ENDPOINT` value. |
| WARNING `device serial unavailable, using the label as device_id` in a `vi transfer` run | Expected inside the `cli` container, where the recorder's block device and `lsblk` are not available; `device_id` (and the advisory lock key) is then the volume label `IC RECORDER`. No action with one recorder. See ADR-0012. |
| Jobs stay `queued` | Transcribe jobs: check `dc ps` (is `worker` healthy?) and `dc logs worker`; the Status page and `GET /api/health` (`worker.stt_state`) say whether the worker can transcribe, and jobs wait until it can. Tag jobs: the same, plus the worker log line `classifier could not be created; retrying in 60s` (M3), which means LangChain could not build the chat model from `LLM_PROVIDER` and `LLM_MODEL` (an unknown provider or model name); fix `.env` and recreate the worker (`dc up -d worker`). A job requeued after a transport error waits out its backoff before it runs again. |
| Recording `failed` with `auth_error` (M3) | `ANTHROPIC_API_KEY` is unset or blank (the job message says so) or the API rejected it (401 or 403). The job is not retried. Set a valid key in `.env`, recreate the worker, then Retry (see Tagging and review, step 3). |
| Recording `failed` with `llm_unavailable` (M3) | A model call kept failing with a transport error (429, 5xx or 529, timeout, connection) even after `LLM_TRANSPORT_RETRIES` retries, in each of `JOB_MAX_ATTEMPTS` job attempts (30 s, 60 s backoff between them). Check the machine's network and Anthropic's status page, then Retry; nothing is wrong with the recording. |
| Recording `failed` with `invalid_output` (M3) | The model's answer stayed invalid after `TAG_MAX_REPAIRS` repairs, and `jobs.last_error` (tooltip on the Status page) holds the validation log as JSON with a code per error (`unknown_key`, `reserved_name`, `duplicate_name`, ...). Retry once; a rising `vi.tagging.repairs` counter in `logs/otel/metrics.jsonl` points at the prompt or the model. If `last_error` is instead an exception type with an HTTP status (for example a 400), the provider refused the request: check that `LLM_MODEL` is a real model name. `no active category to classify against` means every category is deactivated: activate one on `/categories`, then Retry. The previous pending suggestion, if any, is untouched. |
| Tag job `failed` with `io_error` (M3) | The recording has no `done` transcript, or its JSON file in `transcriptions/` is missing or damaged. Check the transcript on the recording detail page; retry transcription first if it failed. An unreadable file is retried with backoff before it fails. |
| `vi tag` exits 2 or 1 | 2: wrong flags (exactly one of `--pending`, `--transcript`, `--all`; `--pending-only` only with `--all`), or the transcript is not `done` or its recording is discarded (un-discard it on the detail page, which queues the re-tag itself). 1: unknown transcript or database unreachable. |
| `health check failed: the database probe raised <Type>` WARNING in `dc logs api` or `logs/otel/logs.jsonl` (M3) | `GET /api/health` answered 503 because `SELECT 1` failed; the exception type is logged and the message is withheld (it can hold the connection string). Health checks are not traced, so this line is the only record. Check `dc ps postgres` and `dc logs postgres`; see also the `api` unhealthy row. |
| Status page banner "worker not running: new recordings wait in the queue"; `worker.state` is `stale` or `never_seen` | The worker has not written its status for 11 minutes (`stale`) or never has (`never_seen`): check `dc ps` and `dc logs worker`; `dc up -d worker` starts it. A worker that was stopped cleanly shows the banner after at most 11 minutes plus one page poll. |
| Status page banner "worker cannot transcribe: model_missing"; transcribe jobs stay `queued` with `model_missing`; worker log `the model folder baked into the image is missing or incomplete; retrying in 60s` | The `/opt/models/fluid-speech-pro` folder in the worker image is missing, incomplete (any of its seven files or the VAD file) or for another revision, so the image was not built from this checkout or the build was cut short. Rebuild with `make compose-up`. Jobs are deferred without using up attempts and resume once the worker is up. |
| Banner "worker cannot transcribe: config_error"; jobs stay `queued` with `transcribe_error` and "engine configuration error" | `STT_MODEL` in your `.env` names something other than `FluidVoice-Labs/fluid-speech-pro-onnx`. An install made before ADR-0022 still has `nvidia/parakeet-tdt-0.6b-v3` there (the default only fills in a missing key): edit your own `.env` (see `.env.example`), then recreate the worker (`dc up -d worker`). The worker writes nothing while it is in this state, and `GET /api/health` shows the new model identity and `ready` once it is fixed. Check that before queueing anything. |
| Recording `failed` with `decode_error` | The audio file is damaged or empty; the job does not retry. Inspect with `ffprobe` on the file in `raw-data/`; nothing is wrong with the stack. A re-recorded file arrives as a new recording. |
| Recording `failed` with `transcribe_error` | The engine raised an unexpected error; the job is retried with backoff up to `JOB_MAX_ATTEMPTS`. Read `dc logs worker` and the trace for the job's `trace_id`; after fixing the cause use Retry or `vi transcribe --recording ID`. `vi transcribe --pending` skips failed recordings and says how many. |
| Transcribe jobs stay `queued` with `transcribe_error`; worker log `engine configuration error` | `STT_ENGINE` or `STT_MODEL` in `.env` names an engine or model with no pinned artefact. Fix `.env` and restart the worker (`dc up -d worker`); the deferred jobs then run. |
| `vi transcribe --recording ID` exits 2 | Either "already transcribed" (a `done` transcript is never replaced, ADR-0009) or the recording is not yet `verified`/`archived`. |

## Comparing transcription models

To give the CPU a rest between files, add `--cooldown SECONDS` to `run` (for example `--cooldown 45`): the run pauses between (model, recording) pairs, outside the timed section, so the RTF figures stay comparable. To change it mid-run, stop the container between pairs (`docker stop <name>`) and start `run <run_id> --resume` again with the new value; combine with `--models <key>` to pause for one model only.

Status: implemented (M6) for `compare-transcription-models`. What the tool is and writes: `docs/architecture/logical.md` (Model comparison), commands and files: `docs/interfaces.md`.

It runs on demand, never from the worker, and is separate from the live pipeline. Plan for about 18 GB of peak memory (Whisper large-v3; the two LLM decoders peak at 14 to 16 GB) and about 6 to 8 hours for the default sample of 20 recordings (design D4); `COMPARE_THREADS` (default 12) sets the CPU threads. Only the first word of `ARGS` decides network access: `fetch-models` goes online, everything else is offline.

1. **Fill the model cache** (once, several GB; the `compare-model-cache` volume, kept across runs). From scratch: `make compare ARGS="fetch-models"` (builds `vi-compare` on first use, which takes a while and several GB). With earlier downloads in a host folder: `make compare-seed SEED=<folder>` copies snapshots found there at the pinned revision, then downloads what is missing. `--models a,b` limits it. Check with `make compare ARGS="models"`: every candidate should show `CACHED yes`.
2. **Draw the sample:** `make compare-cli ARGS="sample"` (`--limit N`, or `--recording ID` once per recording). It reads the database read-only, writes `comparisons/<run_id>/sample.json` and prints the run id. It needs the stack's `postgres` (the `cli` service starts it) and refuses with `comparisons_dir_missing` when `comparisons/` is not mounted.
3. **Run the candidates:** `make compare ARGS="run <run_id>"` (`--models a,b` for a subset). It copies the baseline, re-checks the cuts and transcribes one model at a time; progress is in `comparisons/<run_id>/run.json`. Exit 0 means every pair is done; exit 1 means some pairs failed (their error codes are in `run.json`; the others are kept).
4. **After an interruption** (Ctrl-C, reboot, out of memory): `make compare ARGS="run <run_id> --resume"` continues with the pairs not yet done. Without `--resume` a started run is refused with `run_already_started`.
5. **Compute the metrics:** `make compare ARGS="metrics <run_id>"`. Offline and quick, no model; it reads `sample.json`, `run.json` and `hyp/` and writes `spans.jsonl` and `metrics.json` into the run folder, and lists any recording left out with its reason. Rerun it any time: it overwrites both files. Exit 2: `run_not_found`, `sample_invalid`, `run_not_started` (run step 3 first) or `no_complete_recordings` (no recording has every model done). 
6. **Write the review files:** `make compare ARGS="review-files <run_id>"`. Offline, no model; it writes `review/<recording_id>.md` for each recording and `key.json` (label to model) into the run folder. A file that already has grades or answers is skipped (listed as `skipped`); `--force` overwrites it. Exit 2 `spans_missing`: run step 5 first. Exit 2 `key_invalid`: the run's models changed, or a span of the file changed (a `metrics` re-run gave it new text or bounds), since a skipped file was graded; nothing is written, and `--force` regenerates every file (and its grades are lost).
7. **Agent grading pass** (on your request; the agent works from the review files only and never opens `key.json`, so the blind labels hold until every review is applied). It fills `Agent grade`, `Confidence`, `Severity`, `Rationale` and `Default` for every span (for a minor row `Agent grade`, `Confidence` and `Default`).
8. **Cut the clips:** `make compare ARGS="clips <run_id>"`. Offline; it cuts `clips/<recording_id>_<seg>_<span>.wav` for every `Confidence: low` span from the read-only audio and links it in the file's `Clip` field. Your answers stay untouched. A span past the end of the audio gets no clip (counted as `out_of_range`). Exit 2: `review_invalid`, `sample_invalid`, `audio_changed`, `spans_missing` or `key_invalid` (a review file's spans changed since step 6: regenerate with `review-files --force`); nothing is written then. A `decode_error` on a later recording can stop it part-way: the clips and links already made stay, and running `clips` again resumes (clips that `clips/index.json` shows are current are reused; a clip cut from older span data or audio, or one without an entry, is cut again).
9. **Answer the files** (you; the agent never answers). In each file's `Answer` field (or the minor table's `Answer` column): leave it blank to accept the agent's `Default`; `default` to accept it and record that you reviewed it; the label letters, such as `b, d`; `none: <the correct text>` when no label is right; or `unsure`. Letters and keywords are not case-sensitive. Listen to a clip through its link.
10. **Apply the answers:** `make compare ARGS="apply-review <run_id>"`. Offline; it checks every file and writes `verdicts.jsonl`. It prints the counts and lists each `unsure` span as `unsure <span_id>`. Exit 2 (`review_invalid`: an ungraded span, a value that does not parse, a missing, duplicate or unknown span; `key_invalid`: `key.json` missing or not covering a file, or a span changed since its file was written) names every file and span and writes nothing. Each verdict of a recording whose inputs were checked is written with the `span_sha256` of its span, which `report` checks; a recording applied unchecked (a schema-1 `key.json`) gets none, and `report` counts it as unchecked. A run from before input fingerprints (schema-1 `key.json`) is applied without that check, and the summary ends with `N recordings without input fingerprints`.
11. **Unsure spans:** run `clips` again (it now cuts the `unsure` spans too), re-answer those spans, and run `apply-review` again. A span still `unsure` stays `unresolved`. Each run rewrites `verdicts.jsonl` from the files.

12. **Re-tag with each model's transcript** (`tag`; needs the stack's `postgres` and `ANTHROPIC_API_KEY` in `.env`, and spends money). It answers: would each model's transcript have led the tagger to the category you chose? It runs in the `cli` service, not in `compare`.
    1. *Dry run first:* `make compare-cli ARGS="tag <run_id> --dry-run"`. It calls no model and writes nothing; it prints how many recordings are eligible, which were skipped and why (`no_review`, `discarded`, `review_on_other_transcript`, `no_input_hash`, `input_mismatch`, `baseline_copy_mismatch`), and the planned calls. Only recordings whose current assignment comes from a review of a suggestion made on the baseline transcript are eligible.
    2. *Cost:* one Haiku call per (model, recording, repeat), made one after another. For 20 recordings, 6 models (the baseline and five candidates) and the default 3 repeats that is about 360 calls, plus repair calls when the model's output is invalid. Fewer recordings are eligible in practice, so read the planned count from the dry run. `--repeats N` changes it; with `--repeats 1` the noise floor has no repeat-to-repeat figure.
    3. *The real run:* `make compare-cli ARGS="tag <run_id>"` (add `--repeats N`). It uses the classifier version stored with each reviewed suggestion (its model, prompt and category snapshot), reads the database only, and writes nothing to it. It prints the calls made, failed repeats, token totals and the noise floor (the baseline's disagreement with itself across repeats and with the stored suggestion). Read a model's difference against that floor.
    4. *Outputs* in the run folder, text-free: `tags.jsonl` (one line per call) and `tags-summary.json` (counts, per-model agreement with your chosen category, differences from the baseline, noise floor). Both are written whole at the end, `tags.jsonl` first and the summary last, and a rerun overwrites them; a dry run writes neither. The summary holds the sha256 of its `tags.jsonl` (`tags_sha256`): if a run fails after writing `tags.jsonl` but before the summary, a schema 2 old summary no longer matches the new `tags.jsonl` (a schema 1 summary has no hash); the report flags that in its tag section, and the fix is to run `tag` again.
    5. *Exit codes:* 0 all done; 1 when some repeat failed (`llm_unavailable`, `invalid_output`, `provider_error`; a pair's label is the majority of its successful repeats, and a pair whose repeats all failed is labelled `failed` and left out of the figures), a recording's baseline copy in `hyp/` was missing or differed from production (`baseline_copy_mismatch`), a pair had no usable hypothesis (`no_hypothesis`) or a recording was skipped as `input_mismatch` (the files are still written); 2 with no output written: `provider_failing` (two recordings in a row whose every call ended in a provider error or `llm_unavailable`, or every call of the run did, for example the account is out of credit or the provider is down: the earlier files are kept; one recording the provider refuses only fails its own pairs, unless it is the only eligible recording), the run refusals of `metrics` (`run_not_found`, `sample_invalid`, `run_not_started`, `manifest_invalid`; for `tag` also a `run.json` model key that is not a plain folder name), `llm_auth_failed` (the key is missing or rejected: fix `.env`), `classifier_unavailable` (the provider does not know a stored version's model) and `schema_version_changed` (a reviewed suggestion's classifier version has an older output schema than the current one; the comparison cannot use it); also 2, but not always with nothing written: any error that is not the provider's (the message names its type and says that `tags-summary.json` was not updated; `tags.jsonl` may hold the new lines, which the old summary then does not match). A `provider_error` repeat records no tokens for the calls before it, so the token totals can under-count.
    6. *Telemetry:* `tag` runs the production classifier graph, but the `vi compare` commands set up no telemetry exporter, so its calls export no `tagging.validate` or `tagging.repair` spans and no `vi.tagging.repairs`, and the live pipeline's counts do not include them. The token totals appear only in `tags-summary.json`. It never calls `instrument_langchain()`, so no prompt or transcript text is traced (ADR-0016).
13. **Pipeline signals** (`signals`; no model, no cost): `make compare-cli ARGS="signals <run_id>"`. It reads the database read-only and writes `signals.json` into the run folder: per production transcript model and version, the transcription failure rate and real-time factor, the tagging bucket shares and repair share, and the discard, override and transcript-issue rates of your reviews. It does not depend on the earlier steps beyond `sample.json`. Exit 2: `comparisons_dir_missing` or `run_not_found`. Rerun it any time: it overwrites the file.

14. **Write the report:** `make compare ARGS="report <run_id>"`. Offline, no model, no database (the `compare` service). It reads `metrics.json`, `spans.jsonl`, `verdicts.jsonl`, `run.json` and, when present, `tags-summary.json` and `signals.json` (steps 12 and 13), and writes only `comparisons/<run_id>/report.md`: the adjudicated results, the quantization section, the tag and signals sections, the recommendation with its bootstrap intervals and an appendix of the spans that decided it. It holds transcript text: read it, do not commit or share it. A missing `tags-summary.json` or `signals.json`, or a tag summary that does not match `tags.jsonl`, is a note in its section and the report is still written; run `tag` or `signals` and then `report` again.
15. **Write the text-free copy:** `make compare ARGS="report <run_id> --aggregate-only"`. It writes only `comparisons/<run_id>/report-aggregate.md`, without the appendix and without transcript text.
16. **Publish it:** `make compare-publish RUN=<run_id>` (on the host, no container) copies `report-aggregate.md` to `<DEST>/<run_id>.md`; `DEST=<dir>` changes the folder (default `docs/evaluations/transcription/`, where the results are listed in its `README.md`; add a line there for the new run). Commit that file (it is the only comparison result that goes into git) on a `chore/` branch or the change's branch, as the workflow says. It refuses when `RUN` is not a run id (UUID) or the aggregate file is missing (run step 15).

    `report` exit 2 refuses and writes nothing; each message names the file and the command to run again. `run_not_found` or `sample_invalid`: check the id. `spans_missing`: `metrics.json` or `spans.jsonl` is missing, unreadable, from another run, or their span counts differ; run `metrics <run_id>` again (the review files, grades and answers then need `review-files --force` and a new pass if the spans changed). `verdicts_invalid`: `verdicts.jsonl` is unreadable, or does not fit the run (a verdict for a span that is not a graded span, a model that is not in the run), or a verdict's `span_sha256` is malformed or no longer matches its span (a `metrics` re-run keeps the span ids; the message names each recording and span); run `review-files <run_id> --force`, answer again, and run `apply-review <run_id>`. `report` does not read `key.json`. Verdicts from before `span_sha256` are reported unchecked, and the report header says how many recordings. `review_incomplete`: some graded spans have no verdict (or `verdicts.jsonl` does not exist yet); the message lists the recordings still to review, so answer them (step 9) and run `apply-review`, then `report`. An `unsure` span that is still unresolved does not block the report; it is counted apart.

Refusals (exit 2, nothing written): `model_not_cached` (run step 1; the message names the command), `run_already_started` (add `--resume`, or draw a new sample for a fresh run), `run_params_changed` (a model revision, decoding parameter, library version or `STT_CHUNK_MAX_S` differs from what the run started with: restore it, or start a new run; one run never mixes setups), `run_not_found` (the id is not a folder under `comparisons/`), `sample_invalid`. A leftover `*.tmp` under `hyp/` after a crash is cleaned up by the next `--resume`.

`comparisons/` holds transcript text (the candidates' transcripts in `hyp/`, `spans.jsonl` and the `review/` files), audio (`clips/`) and your answers (`verdicts.jsonl` may hold your `none:` text) and is git-ignored; treat it like `transcriptions/` and do not share it. `make compare-smoke` is a manual check of the whole path with one real model on the three committed fixture recordings in its own throwaway project (about 2.5 GB download unless `VI_COMPARE_STT_CACHE` is warm); it prints counts and timings only.

## Branching and branch protection

Applies to the GitHub repository from milestone 0.

- One integration branch per OpenSpec change (`spec/<change>`), one branch per phase (`phase/<change>/<N>`) merged into it by
  pull request at the phase gate, and a single pull request from the spec branch into `main` once the change is complete.
- `main` and `spec/*` take no direct pushes. GitHub-side protection is on for `main` and `spec/add-voiceintake-initial-scope`
  (applied 2026-11-15 with `deploy/github/protect-main.sh`); run the script for each new `spec/<change>` branch. The pre-push
  hook from `make hooks` also blocks pushes to `main` and `spec/*` locally.
- Changes land by pull request, and the PR needs green CI, including the security jobs (`secrets`, `semgrep`, `trivy-fs`, `trivy-image`).
- Self-approval is allowed (single maintainer).
- One worktree per branch in use (`git worktree add ../VoiceIntake-<slug> <branch>`), so parallel agent sessions never share a
  working tree. The hooks from `make hooks` cover every worktree of the clone.
- Admin bypass is only for exceptional cases and needs a stated reason in the PR.
- Renovate auto-merge is allowed under the same rule: green CI required, no bypass.

## Public snapshot

`immersinn/voice-intake-utils-public` holds snapshots of `main` (ADR-0023). `deploy/publish/manifest.txt` decides what is in them: **anything merged to `main` under an included path becomes public**.

- **See what would be published:** `make public-snapshot` builds and scans the snapshot of `HEAD` (or `COMMIT=<rev>`) in `.throwaway/public-snapshot/`: `tree/`, `file-list.txt` and `not-published.txt`. It pushes nothing. A refusal names the file and the rule; exclude the file or fix it, commit, and run it again.
- **Dry run in CI** (on `main` only): `gh workflow run publish-public.yml`. The snapshot is the run's `public-snapshot` artifact.
- **Publish by hand:** `gh workflow run publish-public.yml -f publish=true`. It must run on the current head of `main`. The target is the repository variable `PUBLIC_REPO`.
- **Publish on each merge:** `gh variable set PUBLISH_ON_MERGE --body true`. To stop: `gh variable delete PUBLISH_ON_MERGE`.
- **"turn GitHub Actions off":** the public repository has a workflow run, so its Actions setting was changed. Turn it off with `gh api -X PUT repos/immersinn/voice-intake-utils-public/actions/permissions -F enabled=false`, delete the runs, and publish again.
- **Replace the deploy key:** delete it under the public repository's Settings, Deploy keys. Then create one with `ssh-keygen -t ed25519 -N ""`, add the public half with `gh repo deploy-key add KEY.pub -R immersinn/voice-intake-utils-public --allow-write`, store the private half with `gh secret set PUBLIC_REPO_DEPLOY_KEY --env public-publish < KEY`, and delete both files.
- **Something private was published:** delete the public repository or make it private first. A later snapshot removes the file but not the earlier commit.

## Development environment

CI (`.github/workflows/ci.yml`) and the images (`deploy/*.Dockerfile`) are the reference. The dev container exists to match them; if the two disagree, CI wins and the dev container is the bug.

Reference versions: Python 3.14, Node 26, uv 0.13.8, gitleaks 8.30.1, trivy 0.76.2, actionlint 1.7.12 and shellcheck 0.11.0 (the one bundled in the actionlint image). `.devcontainer/Dockerfile` pins all of them with checksum-verified downloads; the Makefile pins gitleaks, trivy and actionlint; `security.yml` pins gitleaks and trivy; `ci.yml` pins actionlint. Bump a tool in every file that pins it.

Tests: `pytest` starts a throwaway `postgres:18` container unless `VI_TEST_DATABASE_URL` points at a database you own (the suite truncates every table). It never reads `DATABASE_URL`.

Checks against a running stack (M2; the live stack at each gate, a throwaway one in the CI `e2e` job; the target descriptions in `make help` say which):

- `make test-live`: pytest marker `live`, `tests/live/`. Talks to the API (`VI_LIVE_API`, default `http://127.0.0.1:8000`), reads `transcriptions/` and `logs/otel/` (under `VI_LIVE_DATA_ROOT`, default the repo root), and runs `vi transcribe` and `vi status` in the `cli` container. It never runs a command that can write on the live stack: `vi transcribe --pending`, `--recording` and `--outdated` are refused unless the suite targets a throwaway stack (`VI_LIVE_THROWAWAY=1` from `deploy/throwaway-stack.sh env` and a project other than `voiceintake`), and the tests that need them skip on the live stack and run in `make fresh-run`. It opens the database once, for `transcripts.supersede_reason`, which the API does not serve: one query in a read-only transaction in the `postgres` container that prints transcript ids only. Skips when the API is down. To run it from a worktree against the main checkout's stack, set `VI_LIVE_DATA_ROOT`, `VI_LIVE_COMPOSE_FILES` and `VI_LIVE_COMPOSE_ENV_FILES` to the main checkout's folder, `deploy/compose.yaml` and `.env`.
- `make e2e`: Playwright (`ui/e2e/`) against the UI (`E2E_BASE_URL`, default `http://127.0.0.1:8080`) with the system Chrome (`PW_CHANNEL`, default `chrome`; no browser download). Opens every recording with a `done` transcript and compares the detail page with the front matter and the API. `PW_CHANNEL=""` uses Playwright's bundled Chromium (`npx playwright install chromium`), as CI does.
- `tests/worker/test_real_audio.py` runs in the normal suite on `tests/fixtures/audio/01a1e1b3-….mp3`, a real 86 s recording committed at the user's request (restart mid-job, failure and Retry); its real-model variant is marked `slow`.

### Throwaway stacks

To exercise the pipeline without touching the live stack or the recorder, use `deploy/throwaway-stack.sh` (`--help` lists everything; ADR-0018, `docs/architecture/physical.md`). It runs the same Compose file as a separate project, `voiceintake-uat` by default, on ports +10000 (UI <http://127.0.0.1:18080/>, API 18000), with state under `.throwaway/<project>/` and a fake recorder.

1. Nothing to prepare for the model: the worker image the stack builds carries it (the first build fetches about 2.7 GB from Hugging Face, later builds reuse Docker's layer cache). Use `STT_ENGINE=fake` below to skip real transcription.
2. Start: `make stack-up`, or `deploy/throwaway-stack.sh up --env LLM_PROVIDER=fake --env VI_ALLOW_FAKES=true` for a fake classifier (add `--env STT_ENGINE=fake` for fake transcripts, and `--fixtures DIR` with `--env FAKE_FIXTURES=/app/fixtures/fixtures.json` for canned content; format in `src/voiceintake/stt/fake.py`). A fake without `VI_ALLOW_FAKES=true` makes every service refuse to start (ADR-0017). Extra `.env` lines can also come from `VI_STACK_ENV`.
3. Feed it: `deploy/throwaway-stack.sh seed` (the first committed fixture recording, or files you name, through the real `vi transfer --device`), then `deploy/throwaway-stack.sh wait`. `cli ARGS...` runs a `vi` command in the project's cli container.
4. Test it: `eval "$(deploy/throwaway-stack.sh env)"` then `make test-live` and `make e2e`; the variables point both at the throwaway ports and data (`docs/interfaces.md`). `make test-e2e` needs no stack.
5. Remove it: `make stack-down` (or `deploy/throwaway-stack.sh down`); it removes only that project's containers, volumes, images and `.throwaway/<project>/`, and keeps the comparison model cache.

`make walkthrough` does all of this in one go for the UAT walkthrough: the synthetic notes in `tests/fixtures/walkthrough/` on project `voiceintake-walk` (+12000) with both fakes, the Playwright specs of `ui/e2e/walkthrough/` (one per UAT step of M1 to M3: decisions with the transcript-problem flag and note, shortcuts, category edit and re-tag, bulk accept, un-discard, detail pages, status cards), then `down`. `make fresh-run` is the from-scratch check the CI `e2e` job and the gate both run (`deploy/fresh-run.sh`): project `voiceintake-fresh` (+13000), real STT (the model is inside the worker image the stack builds) and the fake LLM; it backfills the first committed recording, transfers it (a duplicate), a truncated copy and the two later real notes from the fake recorder, waits for all four to be transcribed and tagged, checks the transfer's trace in `logs/otel/`, transfers again, then runs `make test-live`, `make e2e` and the real-speech specs (`ui/e2e/fresh/`: transcripts, queues, one accept, one change, one discard) against it and removes the stack. It takes several minutes; `PW_CHANNEL=""` selects the bundled Chromium. `FRESH_KEEP=1 make fresh-run` leaves the stack up with Jaeger and prints the UI, API and Jaeger addresses; remove it with `deploy/throwaway-stack.sh -p voiceintake-fresh -o 13000 down`. A failed run keeps its logs in `.throwaway/fresh-diagnostics-voiceintake-fresh/`. `WALKTHROUGH_KEEP=1 make walkthrough` leaves the stack up afterwards and prints its UI address, for trying things by hand; remove it with `deploy/throwaway-stack.sh -p voiceintake-walk down`. The specs press decision keys, so their config refuses the live stack: it runs only when `E2E_BASE_URL`'s port is published by the named throwaway project's `ui` container.

The worker logs `FAKES IN USE (...)` at WARNING when a fake is on; seeing it in a log means the stack is not the live one. Never point a fake at real recordings.

Two checks outside `make check` need no running stack: `make test-llm` (M3) makes one live classification through the worker's own graph and chat model (`tests/live/test_live_llm_smoke.py`, pytest marker `llm`). It is not in `make check` or the default test run, needs `ANTHROPIC_API_KEY` exported and fails at once when it is empty. `make test-slow` is the equivalent for the real Parakeet model (marker `slow`).

### Path A: dev container

Open the repository in VS Code and choose "Reopen in Container", or run `npx @devcontainers/cli up --workspace-folder .` (then `devcontainer exec --workspace-folder . bash`). The container provides Python 3.14 (installed by uv), Node 26, uv, make, git, gh, gitleaks, trivy, actionlint and the Docker CLI. `postCreateCommand` runs `uv sync`, `npm ci` in `ui/` and `make hooks`.

- Docker is reached through the host daemon (docker-outside-of-docker), so `make images`, `make secrets`, `make trivy-fs` and Compose run against the host. The workspace is mounted at its host path so bind mounts in `docker run -v "$(PWD):..."` and Compose resolve correctly.
- The recorder's mount (`/run/media/<user>/...` on the host) is not bound into the container. Transfers run through `docker compose run cli`.
- Forwarded ports: 5173 (Vite), 8000 (API), 8080 (UI), 16686 (Jaeger). The uv and npm caches are named volumes.

### Path B: host tools

- uv: install it, then `uv sync`; uv installs Python 3.14 itself from `.python-version`.
- Node 26: use fnm, nvm or Volta, which read `.node-version` (`fnm use`, `nvm install`). `ui/package.json` requires `>=22.12`.
- gitleaks, trivy and actionlint are optional: `make secrets`, `make trivy-fs` and `make workflows` fall back to the official Docker images when the binaries are missing.
- Docker is needed for `make images` and Compose.
- Then `make hooks` once, and `make check` before a PR (`make pre-pr` at a phase gate).

The host Node 22 only matters when running `npm` on the host; it works but prints an engine warning from jsdom, which wants a newer Node. CI and the images use Node 26.
