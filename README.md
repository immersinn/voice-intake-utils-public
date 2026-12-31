# VoiceIntake

Local, single-user pipeline for voice notes from an IC RECORDER: transfer recordings off the device, transcribe them on CPU,
classify them into categories with an LLM, and review the result in a small web UI.

Operations detail (setup steps, host trigger, backups, every error code) lives in [`docs/runbook.md`](docs/runbook.md). The
architecture is in `docs/`; the requirements are in `openspec/specs/`, and the plan of the initial scope is archived in
`openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/`.

> **About the public copy.** Development happens in a private repository. The public one, `immersinn/voice-intake-utils-public`,
> receives a snapshot of its `main` as one commit at a time, so it has no development history. The CI workflows in
> `.github/workflows/` run only in the private repository; they are here to be read. Left out: the owner's voice recordings, the
> real `raw-data/manifest.csv` (see `raw-data/manifest.example.csv`), and the working
> records of the planning (question rounds, retros, reviews, handoffs), so some archived plans link to files that are not here. Tests that need a real recording are skipped, and
> `make fresh-run` and `make compare-smoke` do not work without one. If you use the app from a public fork, do not commit your own
> `raw-data/manifest.csv` as described under Backups: it lists when each of your notes was recorded.

Contents: [How it works](#how-it-works), [Layout](#layout), [Setup](#setup), [Configuration](#configuration),
[Host trigger](#host-trigger), [Compose profiles](#compose-profiles), [Using it](#using-it), [Backups](#backups),
[Development](#development), [CI](#ci), [Branching and branch protection](#branching-and-branch-protection),
[Troubleshooting](#troubleshooting), [Licence](#licence).

## How it works

1. Plugging in the recorder starts `vi transfer` (through a systemd user unit on the host). It copies new files into
   `raw-data/` as `<recording_id>.<ext>`, verifies the hash, then moves the originals into `ARCHIVE/` on the device.
2. The `worker` transcribes each recording locally with Parakeet (CPU) and writes Markdown to `transcriptions/`.
3. The `worker` then asks Claude to sort each transcript into one of your categories. Only the first `TAG_N_CHARS`
   (default 2000) characters of the transcript, the category list and the folder name are sent to the Anthropic API. Audio
   never leaves the machine.
4. You accept, change or reject the suggestions on the Review page at <http://127.0.0.1:8080/review>.

## Layout

| Path | What |
| --- | --- |
| `src/voiceintake/` | Python package: API, worker, CLI (`vi`), classifier |
| `ui/` | React + Vite + Tailwind single-page app |
| `deploy/` | Dockerfiles, Compose stack, collector config, host trigger units |
| `docs/` | Living architecture docs, ADRs, runbook |
| `openspec/` | Planning (OpenSpec changes and specs) |
| `raw-data/`, `transcriptions/`, `logs/`, `backups/` | Data directories: tracked as empty folders, contents ignored (except `raw-data/manifest.csv`) |

## Setup

You need Docker with Compose, [uv](https://docs.astral.sh/uv/) and `make`. Ports bind to 127.0.0.1 only.

With Claude Code, the `project-setup` skill ([`.claude/skills/project-setup/`](.claude/skills/project-setup/SKILL.md)) walks you
through these steps one at a time, starting with a read-only preflight check. Ask it to "set up VoiceIntake".

```bash
cp -n .env.example .env     # then edit .env: set POSTGRES_PASSWORD, check TZ, DEVICE_*, HOST_UID/HOST_GID (id -u, id -g)
make compose-up             # build and start postgres, migrate, api, worker, ui, otel-collector
curl -s http://127.0.0.1:8000/api/health
```

Open <http://127.0.0.1:8080/>. The first worker start downloads the Parakeet model (about 490 MB) before any recording is
transcribed. Stop with `make compose-down` (keeps the database volume). `make compose-smoke` is a cold-start check that ends
with `down -v`, which deletes the database volume: do not run it on a database you want to keep. Existing audio in
`raw-data/` is imported once with `vi backfill raw-data` (see [Using it](#using-it)).

Full setup steps, including the `logs/otel/` ownership check: [runbook, Setup](docs/runbook.md#setup).

## Configuration

Settings are environment variables, read from `.env` in the repository root (`.env.example` is the committed template, and
`.env` is git-ignored). Defaults live in `src/voiceintake/config.py`. Compose passes `.env` to the Python services and sets
`POSTGRES_HOST` and `OTEL_EXPORTER_OTLP_ENDPOINT` for the container network. `vi config` prints the effective non-secret
settings. After editing `.env`, recreate the affected containers (`docker compose -f deploy/compose.yaml --env-file .env up -d --force-recreate api worker`):
Compose passes `.env` to a container only when it is created.

### General

| Key | Default | What it does |
| --- | --- | --- |
| `TZ` | `UTC` | Time zone of the recorder's file names, for example `Europe/Paris`; set your own, or recording times are wrong; `recorded_at` is parsed in it and stored as UTC |
| `HOST_UID` / `HOST_GID` | `1000` / `1000` | User the `cli` and collector containers run as; set to `id -u` and `id -g` |

### Device and transfer

| Key | Default | What it does |
| --- | --- | --- |
| `DEVICE_LABEL` | `IC RECORDER` | Volume label of the recorder |
| `DEVICE_MOUNT_ROOT` | `/run/media/immersinn` | Where the desktop mounts removable media; the recorder is `DEVICE_MOUNT_ROOT/DEVICE_LABEL`. Change it to your own user |
| `DEVICE_AUDIO_EXTENSIONS` | `mp3,wav` | File extensions treated as recordings (case-insensitive) |
| `DEVICE_EXCLUDE_FOLDERS` | `RADIO01` | Folders under `REC_FILE/` that are skipped |
| `TRIGGER_POLL_S` | `5` | Host trigger: how often it checks for `REC_FILE` and for unplug. Read by the installer |

### Data directories

| Key | Default | What it does |
| --- | --- | --- |
| `RAW_DATA_DIR` | `raw-data` | Audio named by recording ID, plus `manifest.csv` |
| `TRANSCRIPTS_DIR` | `transcriptions` | Transcript Markdown files |
| `LOGS_DIR` | `logs` | Telemetry files (`logs/otel/*.jsonl`) |
| `MODEL_CACHE_DIR` | `model-cache` | Where the worker stores the downloaded speech model |

### Job queue and worker

| Key | Default | What it does |
| --- | --- | --- |
| `JOB_LEASE_S` | `120` | How long a running job is reserved before another worker may take it |
| `JOB_HEARTBEAT_S` | `30` | How often a running job renews its lease; must be below `JOB_LEASE_S` or settings fail to load |
| `JOB_MAX_ATTEMPTS` | `3` | Attempts per job before it is `failed` |
| `TRANSCRIBE_CONCURRENCY` | `1` | Number of transcription threads |
| `TAG_CONCURRENCY` | `2` | Number of tagging threads |

### Transcription

| Key | Default | What it does |
| --- | --- | --- |
| `STT_ENGINE` | `parakeet` | Speech engine |
| `STT_MODEL` | `nvidia/parakeet-tdt-0.6b-v3` | Model; the pinned English-only `nvidia/parakeet-tdt-0.6b-v2` is also accepted |
| `STT_THREADS` | `8` | CPU threads for transcription |
| `STT_CHUNK_MAX_S` | `30` | Longest audio chunk, in seconds |

### Tagging

| Key | Default | What it does |
| --- | --- | --- |
| `LLM_PROVIDER` | `anthropic` | LangChain provider name |
| `LLM_MODEL` | `claude-haiku-5-5` | Model name |
| `LLM_TRANSPORT_RETRIES` | `3` | Retries per model call on 429, 5xx, timeout and connection errors |
| `TAG_N_CHARS` | `2000` | Characters of each transcript sent to the API (and shown as the excerpt in the UI) |
| `TAG_T_HIGH` | `0.80` | Confidence at or above which a suggestion goes to the High queue |
| `TAG_MAX_REPAIRS` | `2` | Repair attempts after an invalid model answer |
| `REVIEWER_NAME` | `local` | Name recorded on reviews and category edits |

### UI and metrics

| Key | Default | What it does |
| --- | --- | --- |
| `UI_POLL_S` | `5` | Status page refresh interval while jobs are active |
| `METRICS_GAUGE_S` | `30` | Interval of the pending-review gauge and the worker's metric export |

### Telemetry

| Key | Default | What it does |
| --- | --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` | Where services send telemetry |
| `OTEL_FILE_ROTATE_MB` | `50` | Size at which the collector rotates a JSONL file |
| `OTEL_FILE_KEEP` | `10` | Rotated files kept |
| `JAEGER_URL` | unset | When set (for example `http://127.0.0.1:16686`), the UI links to traces; restart `api` after changing it |

### Database

| Key | Default | What it does |
| --- | --- | --- |
| `POSTGRES_USER` | `voiceintake` | Database user |
| `POSTGRES_DB` | `voiceintake` | Database name |
| `POSTGRES_HOST` | `postgres` | Database host (Compose sets it for containers) |
| `DATABASE_URL` | unset | Full SQLAlchemy URL; when unset it is built from the `POSTGRES_*` keys |

### Secrets

| Key | Default | What it does |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | empty | Claude API key for tagging. Lives only in `.env`. Blank means every tag job fails with `auth_error` |
| `POSTGRES_PASSWORD` | empty | Database password; required. It is applied only when the `pgdata` volume is first created |

Never commit `.env` or paste a key into a shell command. `make secrets` (gitleaks) scans for leaks.

### Fake engines (throwaway stacks only)

For tests and walkthroughs that must not download the model or call the API, a throwaway stack can replace the engines with
fakes. These keys are for the throwaway stack only; never set them in the `.env` of the live stack. Without
`VI_ALLOW_FAKES=true` every service refuses to start when a fake is selected, and the worker logs a warning while one is on.

| Key | Value | What it does |
| --- | --- | --- |
| `STT_ENGINE` | `fake` | Transcribe without the Parakeet model; transcripts record engine and model `fake` |
| `LLM_PROVIDER` | `fake` | Classify without calling the Anthropic API; suggestions record provider `fake` |
| `VI_ALLOW_FAKES` | `true` | The opt-in the services require before they accept a fake (default `false`) |
| `FAKE_FIXTURES` | path | JSON file of canned transcripts and classifications, keyed by the audio file's sha256 (format in `src/voiceintake/stt/fake.py`) |

## Host trigger

A systemd user path unit starts a transfer when the recorder is mounted. Install it after the stack works:

```bash
bash deploy/install-host.sh --dry-run   # preview
make host-install                       # write the units to ~/.config/systemd/user/ and enable the path unit
systemctl --user status voiceintake-transfer.path    # active (waiting)
findmnt -n -o PROPAGATION --target /run/media/$USER  # should print shared
```

The installer reads `DEVICE_MOUNT_ROOT`, `DEVICE_LABEL` and `TRIGGER_POLL_S` from `.env`; rerun it after changing any of them.
The path unit watches the mount directory (inotify does not see mounts); the service waits up to 30 s for `REC_FILE`, runs
`vi transfer --trigger auto`, then stays running until the recorder is unplugged so the path unit does not fire again. Remove
the units with `bash deploy/install-host.sh --uninstall`.

If the path unit proves unreliable, `deploy/host/99-voiceintake.rules.example` is a commented udev rule that starts the service on
device add. It is not installed by the script; read its comments first, because it fires before the volume is mounted
(ADR-0002). Details: [runbook, Host trigger](docs/runbook.md#host-trigger).

## Compose profiles

The default profile starts the stack. Two optional profiles:

| Profile | Adds | Use |
| --- | --- | --- |
| `tools` | `cli` | One-shot `vi` commands (`docker compose ... run --rm cli vi ...`); no flag is needed for `run` |
| `tracing` | `jaeger` on <http://127.0.0.1:16686/> | Trace UI. Start it before the runs you want to inspect: Jaeger shows only spans sent while it was running |

```bash
docker compose -f deploy/compose.yaml --env-file .env --profile tracing up -d jaeger
```

Always pass `--env-file .env` when calling `docker compose` by hand: Compose otherwise looks for `deploy/.env`.

A second, throwaway stack can run next to the live one without touching its database or ports. `deploy/throwaway-stack.sh`
(`make stack-up`, `make stack-down`) runs it as its own Compose project (default `voiceintake-uat`; the name `voiceintake` is
refused), with every published port moved by 10000 and its data, generated `.env` and a fake recorder under
`.throwaway/<project>/`. `deploy/throwaway-stack.sh --help` lists its commands (`up`, `seed`, `wait`, `env`, `cli`, `down`,
`fetch-model`); `fetch-model` copies the model out of the live `model-cache` volume once, read-only, so a throwaway stack never
downloads it. `make compose-smoke` uses the same mechanism (project `voiceintake-smoke`), so it never touches the live data.

## Using it

Run `vi` commands through the `cli` container, from the repository root:

```bash
docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi --help
```

| Command | What it does |
| --- | --- |
| `vi transfer [--device PATH] [--trigger auto\|cli]` | One transfer from the recorder: copy, verify, archive. Normally started by the host trigger |
| `vi backfill DIRECTORY` | One-time, idempotent import of existing audio and transcripts, for example `vi backfill raw-data` |
| `vi archive-map [--csv]` | Print the recording ID to original name mapping; `--csv` prints the `manifest.csv` format |
| `vi status` | Per-stage counts and failed recordings |
| `vi transcribe --pending` / `--recording ID` | Queue transcription for recordings the sweep missed, or retry one |
| `vi tag --pending` / `--transcript ID` / `--all [--pending-only]` | Queue tagging for missed transcripts, retry one, or re-tag everything. `--all` sends every excerpt to the API again and costs tokens |
| `vi config` / `vi version` | Effective non-secret settings as JSON / version |

`transcribe` and `tag` only queue work; the worker does it. There is no `vi review`: review happens in the UI.

| Page | URL | Purpose |
| --- | --- | --- |
| Status | <http://127.0.0.1:8080/> | Counts, recordings, failed jobs and Retry |
| Transfers | <http://127.0.0.1:8080/transfers> | Transfer run history |
| Review | <http://127.0.0.1:8080/review> | High, Low and New suggestion queues |
| Categories | <http://127.0.0.1:8080/categories> | Create, edit and deactivate categories (each edit is a new version) |

To turn on tagging, put `ANTHROPIC_API_KEY=...` in `.env`, then recreate the worker and api
(`docker compose -f deploy/compose.yaml --env-file .env up -d --force-recreate api worker`). Details: [runbook, Tagging and review](docs/runbook.md#tagging-and-review).

## Backups

The database holds the recording ID to original name mapping and the review decisions; `raw-data/` holds the audio. Back up
both. Scheduled backups arrive with the follow-up change `add-db-backup`; until then:

```bash
docker compose -f deploy/compose.yaml --env-file .env exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backups/voiceintake-$(date +%F).sql
```

`raw-data/manifest.csv` is rewritten after every transfer and backfill and is the one tracked data file: in a private repository, commit it afterwards
(`git add raw-data/manifest.csv`). It lists original file names only; the audio stays ignored. Restore steps and restoring
original file names: [runbook, Backups and restore](docs/runbook.md#backups-and-restore).

## Development

```bash
uv sync                 # Python 3.14 environment
make hooks              # pre-commit, commit-msg and the pre-push guard
make check              # ruff, format, pyright, tests with coverage, eslint, Vitest, actionlint, gitleaks, trivy fs
make help               # every target
```

`make check` runs the local subset of CI (not Semgrep, not the image scan). Changed lines need 95 % coverage and the package
total may not drop. At a phase gate run `make pre-pr`, which adds `make images` and `make trivy-image`. Tests start a
throwaway `postgres:18` container; they never touch `DATABASE_URL`. Dev container and host-tool setup: [runbook, Development environment](docs/runbook.md#development-environment).

Checks outside `make check`:

| Target | What it does |
| --- | --- |
| `make test-slow` | Real Parakeet run (downloads the model unless cached) |
| `make test-llm` | One live Claude call through the classifier; needs `ANTHROPIC_API_KEY` exported |
| `make test-live` | Read-only checks against the running stack and its real data |
| `make e2e` | Playwright against the running stack's UI (`E2E_BASE_URL`, default <http://127.0.0.1:8080>) |

`make test-e2e` runs the in-process end-to-end test (`tests/e2e/`: fake recorder, fake engines, transfer to review through the
API). `make walkthrough` brings up a throwaway stack with the fake engines and synthetic notes and runs the Playwright UAT
walkthrough against it. To run `make test-live` or `make e2e` against a throwaway stack instead of the live one, first
`eval "$(deploy/throwaway-stack.sh env)"`. `make fresh-run` does the whole from-scratch check on its own throwaway project (real
STT, fake LLM, backfill, transfer, `make test-live`, `make e2e`); it is what the CI `e2e` job and the phase gate run.

Pull request workflow: work on a `phase/<change>/<N>` branch in its own `git worktree`; run `make check`, then the review skills
named in `AGENTS.md`; open a pull request into the spec branch with what changed, which tasks it closes, a `Docs:` line and
the review and scan results. Commits follow conventional commits with package-name scopes (`feat(transfer): ...`).

## CI

Workflows in `.github/workflows/`:

| Workflow | Trigger | Jobs |
| --- | --- | --- |
| `ci.yml` | push to `main`, pull requests once ready for review, manual | `workflows-lint`, `py-lint`, `py-test`, `ui-lint`, `ui-test`, `ui-build`, `docker-build`, `compose-smoke`, `e2e` |
| `security.yml` | same, plus a weekly schedule | `secrets`, `semgrep`, `trivy-fs`, `trivy-image` |
| `stt-real.yml` | manual only | One real Parakeet run |
| `llm-live.yml` | manual only | One live Claude call; needs the `ANTHROPIC_API_KEY` repository secret |

The heavy jobs (`docker-build`, `compose-smoke`, `e2e`, `trivy-image`) run only for pull requests into `main`, pushes to `main`, the
schedule and a manual run with `full=true`; draft pull requests run nothing. The full table is in
`docs/architecture/physical.md` ("CI and quality gates").

The `e2e` job runs `make test-e2e`, then `make fresh-run`: a throwaway stack from scratch (project `voiceintake-fresh`) with
the committed recording backfilled and transferred, transcribed by the real model from `actions/cache` and tagged by the fake
LLM, against which `make test-live` and `make e2e` run. It then runs the walkthrough on its own stack.

## Branching and branch protection

One integration branch per OpenSpec change (`spec/<change>`), a branch per phase (`phase/<change>/<N>`) rebase-merged into it by
pull request when the phase gate passes, and one pull request from the spec branch into `main` when the whole change is done,
squash-merged into a single commit. Policy for `main` and for every `spec/*` branch:

1. A pull request is required; direct pushes are blocked. Force pushes and deletions are disabled.
2. These status checks must pass before merge: `workflows-lint`, `changes`, `py-lint`, `py-test`, `ui-lint`, `ui-test`, `ui-build`, `docker-build`, `compose-smoke`, `e2e`, `secrets`, `semgrep`, `trivy-fs`, `trivy-image`.
3. Zero approvals required; the owner may self-merge once checks pass. Renovate auto-merge follows the same rule.
4. Linear history is required and conversations must be resolved.
5. Administrators may bypass only in an emergency, and must state the reason in the PR.

The server-side policy is on for `main` and every `spec/*` branch of the private repository. Locally, `make hooks` also installs a
pre-push hook that refuses pushes to `main` and `spec/*` (`deploy/git-hooks/pre-push`, installed natively; `ALLOW_MAIN_PUSH=1` is the
deliberate escape hatch, and the server rule still rejects the push). Apply or re-apply the server-side policy with the GitHub CLI
(`gh auth login` first):

```bash
deploy/github/protect-main.sh                                   # main
deploy/github/protect-main.sh OWNER/REPO spec/add-voiceintake-initial-scope   # the spec branch
```

Re-run the script whenever a CI job name in `.github/workflows/ci.yml` or `security.yml` changes, because the required status checks match on those names, and once for every new `spec/<change>` branch (the REST endpoint protects one branch at a time; the by-hand rule can use the pattern `spec/*`).

To set it by hand instead: GitHub repo → Settings → Branches → Add rule (branch name patterns `main` and `spec/*`), then tick the options above.

## Troubleshooting

`dc` below means `docker compose -f deploy/compose.yaml --env-file .env`. The full table with every error code is in
[runbook, Troubleshooting](docs/runbook.md#troubleshooting).

| Symptom | Fix |
| --- | --- |
| Compose says `set POSTGRES_PASSWORD in .env` | Add `--env-file .env`; Compose looked for `deploy/.env` |
| `migrate` exits non-zero, `database unreachable` | `POSTGRES_PASSWORD` is empty, or `.env` changed after the `pgdata` volume was created (the password is set only at first creation) |
| No transfer starts on plug-in | `systemctl --user status voiceintake-transfer.path` and `journalctl --user -u voiceintake-transfer.service`; confirm the mount is exactly `DEVICE_MOUNT_ROOT/DEVICE_LABEL` and contains `REC_FILE/`; rerun `make host-install` after changing `.env` |
| Mount propagation: `device not found` or `discovered=0` although the recorder is mounted | Host propagation is not shared, so a container started before the mount cannot see it. `sudo mount --make-rshared /` (not persistent), or rely on `run --rm`, which starts a fresh container |
| The `.path` unit does not re-trigger | By design it fires once per plug-in: the service stays running until unplug. Unplug and plug in again for a new run; to run by hand use `dc run --rm cli vi transfer` |
| Tag jobs fail with `auth_error` | `ANTHROPIC_API_KEY` is blank or rejected. Set it in `.env`, recreate `worker` and `api` (`dc up -d --force-recreate api worker`), then Retry on the Status page or `vi tag --all --pending-only` |
| Jobs stay `queued` | `dc ps` and `dc logs worker`. On first start the worker is still downloading the speech model |
| Transcription `model_download_failed` | The model download from github.com failed (network, proxy or checksum). The worker retries every 60 s and queued jobs resume on their own; `GET /api/health` shows `stt_model_cached: true` when it is done |
| `logs/otel/` empty or collector permission errors | The directory is owned by root: `sudo chown -R $USER logs`, then `dc restart otel-collector` |

## Licence

Copyright (C) 2026 immersinn <immersinn@gmail.com>

VoiceIntake is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public
License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version
(AGPL-3.0-or-later). It is distributed without any warranty; see [`LICENSE`](LICENSE). Hand-written code files carry one
`SPDX-License-Identifier: AGPL-3.0-or-later` line as their first line, and `make spdx-check` (part of `make check`) fails
when one lacks it. `make license-check` (also part of `make check` and CI) fails when a dependency's licence is not
compatible.

The Parakeet speech model (CC-BY-4.0) is downloaded at first run and not redistributed; attribution is in [`NOTICE`](NOTICE).
Dependency and model licensing is described in [`docs/licensing.md`](docs/licensing.md).
