---
name: project-setup
description: Walk a new user through first-time setup of VoiceIntake, from a fresh clone to a healthy stack and the first recordings. Use when asked to set up, install or get started with VoiceIntake on a new machine, for onboarding, "how do I get started", "set up VoiceIntake", or a first run. Not for day-to-day stack operations (use docker-stack).
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/preflight.sh:*)
---

Guide the user one step at a time. Run the check for a step, report it in a line, and go on only when it is ok. Ask before any step
that changes their machine (installing, writing `.env`, building images, installing units). Link to the README rather than
repeating it; the details are in [README, Setup](../../../README.md#setup) and [runbook, Setup](../../../docs/runbook.md#setup).

## Rules

- Never print, cat or echo `.env`. Check a key with `grep -qE '^KEY=.+' .env && echo set`. Edit `.env` with the Edit tool, only the
  keys named below.
- The Anthropic API key is typed by the **user** into `.env`. Never ask them to paste it in chat, never read it back.
- Never `docker compose down -v`, never reset `pgdata`, never overwrite an existing `.env`.
- Recorder and pipeline data (`raw-data/`, `transcriptions/`, `logs/`, the database) are reached only through the project's commands
  (`vi ...`, the UI, the docker-stack scripts).
- Everything else about running the stack is the [docker-stack skill](../docker-stack/SKILL.md).

## Steps

1. **Preflight.** Run `${CLAUDE_SKILL_DIR}/scripts/preflight.sh` (read-only, one line per check; `missing` and `!!` say what to do).
   It shows what is already in place, so skip steps that are ok. Needed to run: Docker Engine with Compose v2 and `make`. Needed to
   develop only: `uv` (Python 3.14) and Node >=22.12 (`ui/package.json`). Needed for the recorder trigger: a systemd user session.
   Help the user install what is missing, asking first.
2. **Clone-level setup (developers only).** `uv sync`, and `npm ci` in `ui/`. A user who only runs the stack skips this: the
   images build inside Docker.
3. **`.env`.** Only when none exists: `cp -n .env.example .env`. Then, with the Edit tool and the user's go-ahead:
   - `POSTGRES_PASSWORD`: generate with `openssl rand -hex 16` (the value goes into the file, not into the chat). It is fixed when
     the database volume is first created; changing it later does not change the database.
   - `HOST_UID` and `HOST_GID`: from `id -u` and `id -g`. `TZ`: ask.
   - `DEVICE_MOUNT_ROOT` and `DEVICE_LABEL`: where their desktop mounts the recorder (`/run/media/$USER` or `/media/$USER`) and its
     volume label. Ask them to plug it in and run `findmnt -rn -o TARGET | grep -i media` (or read the label in the file manager);
     the recorder's files must be under `DEVICE_MOUNT_ROOT/DEVICE_LABEL/REC_FILE/`. No recorder yet: leave the defaults.
   - `ANTHROPIC_API_KEY`: tell the user to open `.env` in their own editor and type the key after the `=`. Wait; then check
     with the `grep -qE` form. Without it recordings are transcribed but every tag job fails with `auth_error`.
   Key meanings: [README, Configuration](../../../README.md#configuration). Run `preflight.sh` again.
4. **Start the stack.** `mkdir -p logs/otel`, then `make compose-up` (builds, migrates, waits for health; the first build takes a
   while). On the first start the worker downloads the speech model (about 490 MB), and jobs stay `queued` until it is cached.
   Confirm with `${CLAUDE_SKILL_DIR}/../docker-stack/scripts/status.sh` (every `!!` explained in the docker-stack skill) and
   `GET /api/health` showing `stt_model_cached: true`. Open <http://127.0.0.1:8080/>. Failures:
   [README, Troubleshooting](../../../README.md#troubleshooting).
5. **Host trigger (optional, changes the user's host).** Preview with `bash deploy/install-host.sh --dry-run`, show the user what it
   would write to `~/.config/systemd/user/`, and run `make host-install` only on their go-ahead. Verify with
   `systemctl --user status voiceintake-transfer.path` (active, waiting) and `findmnt -n -o PROPAGATION --target <DEVICE_MOUNT_ROOT>`
   (shared). Rerun it after changing a `DEVICE_*` key. Details: [README, Host trigger](../../../README.md#host-trigger).
6. **First recordings.** Either plug in the recorder (the trigger starts a transfer), or run one by hand through the `cli`
   container: `docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transfer`. Existing audio in a folder the user
   names: `... run --rm cli vi backfill <folder>` (one-time and idempotent; the user chooses the folder). Then `vi status` and the
   Status page show the recordings move through transfer, transcription and tagging. The `vi` commands are in
   [README, Using it](../../../README.md#using-it).
7. **Next.** The Review page (<http://127.0.0.1:8080/review>) is where the user accepts or changes suggestions; those decisions are
   theirs, never the agent's. Day-to-day operation: docker-stack. Backups: [README, Backups](../../../README.md#backups).

Finish with a short summary: what is running, what was skipped (trigger, API key, development tools), and the one next action.
