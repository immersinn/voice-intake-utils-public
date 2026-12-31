---
name: docker-stack
description: Start, inspect, exercise and stop the local Docker Compose stack (postgres, migrate, api, worker, ui, otel-collector, optional cli and jaeger). Use when asked to run the app, bring the stack up or down, check its status, health or logs, query the database read-only, run a `vi` command in the cli container, run the live suites, move the stack to a new branch for UAT, or troubleshoot the stack.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/status.sh:*), Bash(${CLAUDE_SKILL_DIR}/scripts/logs.sh:*)
---

The stack is `deploy/compose.yaml` (project `voiceintake`). Every published port binds 127.0.0.1. The live stack runs from the **main
checkout**, which holds the only `.env`. Pipeline data (`raw-data/`, `transcriptions/`, the database, the recorder) is reached through
the `cli` service or the read-only scripts below, never by hand (AGENTS.md).

## Coordination

- Calls to the live stack come from the user's request or from a procedure in this skill. Nothing else.
- Sub-agents use only the read-only scripts, and only when their brief allows it. Never `make test-live`, `make e2e`,
  `make test-llm` or anything that changes the stack.
- The `script-runner` agent (Haiku) can run `status.sh` or one query and return a condensed result. Use it to keep long output
  out of the main context.

## Scripts (read-only; `status.sh` and `logs.sh` pre-approved)

Run each as its own call, exactly as written: no pipes, no `cd`, no `&&`. They work from a worktree (it has no `.env`, so they use the
main checkout's) and print a `note:` line when they do. Each has `--help`.

| Command | Does |
| --- | --- |
| `${CLAUDE_SKILL_DIR}/scripts/status.sh` | checkout and image, `ps -a`, health of api, ui and collector, migrate exit code, `alembic_version` against the head in `src/voiceintake/db/migrations/versions/`, `llm_key_configured`, job counts. `!!` marks a problem |
| `${CLAUDE_SKILL_DIR}/scripts/db-query.sh "SQL"` | one statement; `--table` for aligned output. Only SELECT, WITH, SHOW, EXPLAIN, TABLE, no inner `;`, no `set_config` or dynamic-SQL functions, in a read-only transaction, as the role `pg_read_all_data`. **Not pre-approved**: the connection itself is the superuser, so these guards stop accidents, not a determined query; each run asks. Never hand-type `docker compose exec ... psql` |
| `${CLAUDE_SKILL_DIR}/scripts/logs.sh SERVICE [N]` | last N lines (default 100) of one service |

## Preconditions

- Docker Compose v2 and a `.env` in the main checkout. Never print, cat or echo `.env`. Check a key is set without showing it:
  `grep -qE '^KEY=.+' .env && echo set`. Keys a branch adds: `diff <(grep -oE '^[A-Z_]+=' .env.example | sort) <(grep -oE '^[A-Z_]+=' .env | sort)`.
- Fresh setup only, never over an existing `.env`: `[ -e .env ] || cp .env.example .env`, then set `POSTGRES_PASSWORD`
  (`openssl rand -hex 16`), `HOST_UID=$(id -u)` and `HOST_GID=$(id -g)` with the Edit tool.
- `ANTHROPIC_API_KEY` is needed since M3. Blank, every tag job fails `auth_error` and is not retried. Leave it blank only to hold tagging.
- `mkdir -p logs/otel` (the collector writes there).

## Invocation

Canonical: `docker compose -f deploy/compose.yaml --env-file .env <args>`, run from the main checkout. Below, `dc` means that.
Mutating commands (`up`, `down`, `run`) never run from a worktree: its bind mounts would point at the worktree's empty data folders.

| Command | Does |
| --- | --- |
| `make compose-up` | `dc up -d --build --wait`: build, run the one-shot `migrate`, start, wait for health. Changes the live stack |
| `make compose-down` | `dc down`, keeps volumes |
| `make compose-config` | renders the file with both profiles (`config -q`), a syntax check |
| `make compose-smoke` | cold start, checks, restart, then `down -v`, always on its own throwaway project `voiceintake-smoke` (see Throwaway stacks), never on `pgdata`. `SMOKE_KEEP=1` leaves it running |
| `make host-install` | installs the systemd user trigger; changes the user's host, run only when asked |

## Services and ports

| Service | Port | Notes |
| --- | --- | --- |
| api | 8000 | `/api/health` (`db`, `stt_model_cached`, `llm_key_configured`), `/api/stats`, `/api/docs` |
| ui | 8080 | proxies `/api` to api |
| otel-collector | 4318 (OTLP), 13133 (health) | writes JSONL to `logs/otel/` |
| postgres | 5432 | |
| jaeger | 16686 | only with `--profile tracing` |
| migrate, worker | none | migrate is one-shot; worker has a file-based healthcheck |
| cli | none | only with `--profile tools`; use `run --rm` |

## Mounts

Bind mounts from the repo root: `raw-data/` (read-only in api and worker; `cli` writes it), `transcriptions/` (read-only in api,
written by worker), `logs/`. Named volumes: `pgdata`, `model-cache`. The `cli` service also binds `DEVICE_MOUNT_ROOT` (rslave).
Verify: `docker inspect voiceintake-api-1 -f '{{range .Mounts}}{{.Source}} -> {{.Destination}} ({{.Mode}}){{"\n"}}{{end}}'`.

## Inspect (read-only)

- Start with `status.sh`; then `db-query.sh` and `logs.sh`. Raw forms: `dc ps -a`, `dc logs --no-color --tail=100 <service>`.
- Health: `curl -fsS http://127.0.0.1:8000/api/health`, `:13133`, `:8080/api/health`.
- Telemetry: `ls logs/otel/`, `tail -n 20 logs/otel/traces.jsonl` (pipeline data, read only).

## Exercise (`dc run --rm cli vi ...`)

| Command | Effect |
| --- | --- |
| `--help`, `version`, `config`, `status`, `archive-map [--csv]` | read-only; `config` prints non-secret settings |
| `transfer --device "<mount>" --trigger manual` | copies from the recorder into `raw-data/`; user's request or a fake device directory |
| `backfill <dir>` | imports audio from a directory; same rule |
| `transcribe --pending` or `--recording ID` | queues transcribe jobs for the worker |
| `tag --pending`, `--transcript ID` or `--all [--pending-only]` | queues tag jobs. `--all` sends every excerpt to the Claude API and costs tokens |

- After code changes: `make compose-up`, or `dc up -d --build api worker ui`. Traces: `dc --profile tracing up -d jaeger`, then
  <http://127.0.0.1:16686/> (service `vi-cli`).
- **`.env` edits** reach a container only when it is created. After one, run `dc up -d --force-recreate api worker` (cli reads it at
  each `run`), then `status.sh`: `llm_key_configured` must be `true`. That only says the key is not blank; a wrong key shows as `auth_error`.

## Live suites (read-only against the live stack, never in CI)

Only on the user's request or at a gate, one at a time, with no other session using the stack.

- `make test-live`: `tests/live` (API, `transcriptions/`, `logs/otel/`, `vi transcribe` in the cli container). Skips if the API is down.
- `make e2e`: Playwright against the UI (`E2E_BASE_URL`, default `http://127.0.0.1:8080`), system Chrome.
- `make test-llm`: one real Claude API call, needs `ANTHROPIC_API_KEY` exported. Costs tokens; only when asked.

## Long runs

A job that takes long (a real model run, a big backfill, a long suite) is reported as it goes, without the user having to ask
(round 4 F8):

- At the start, give the ETA and how it was estimated (audio length × the model's measured real-time factor, the previous run).
- For a job expected to take more than 30 minutes, schedule a progress line every 15 minutes: done, failed, current item, ETA,
  CPU and memory of its container (`docker stats --no-stream <name>`). Counts and ids only, never transcript text. Delete the
  schedule when the job ends, and report the result once.
- The laptop gets hot under a sustained CPU load. `vi compare run --cooldown SECONDS` pauses between pairs. Mention it when a
  run will hold the CPU for hours; the user chooses.

## Move the live stack to new code (UAT)

This changes the live stack: get the user's go-ahead at step 1. `pgdata` is never reset; no `down -v`. Everything runs in the main checkout.

1. Ask, naming the branch and what changes: the main checkout's branch, rebuilt images, recreated containers, `migrate` upgrading the database.
2. `status.sh` as the baseline. `git status --short` in the main checkout must be clean, and no other session may use it.
3. Push the branch, then in the main checkout `git fetch && git checkout --detach origin/<branch>`: the pushed commit, detached,
   because the phase worktree keeps the branch itself checked out (git refuses a second checkout of it). For a later fix,
   push and repeat this step. Never remove the phase worktree for this.
4. Compare `.env` with `.env.example` (Preconditions). Missing keys: ask the user to add them; do not edit `.env` unasked.
5. If a key the branch needs is missing (for example `ANTHROPIC_API_KEY`), hold the worker so it cannot fail jobs for good:
   `dc up -d --build --wait --scale worker=0`. Otherwise `make compose-up`.
6. `status.sh`: `migrate exit code: 0`, `alembic_version` equals the head, every service healthy, expected `llm_key_configured`.
   If `migrate` fails: `logs.sh migrate`, stop, report. Do not touch the database or downgrade it.
7. Key added later: `dc up -d --force-recreate api worker` (this also starts a held worker), then `status.sh`.
8. Report to the user: branch, commit, image build time, `alembic_version`, job counts. The user decides where the checkout stays
   after UAT; at close-out it goes back to the spec branch (`phase-lifecycle`).

## Throwaway stacks

A throwaway stack is its own Compose project with its own volumes, ports and data folders under `.throwaway/<project>/`
(git-ignored). It is the only place where destructive or deciding actions run: `down -v`, scripted walkthroughs, UAT rehearsal,
seeding a fake recorder. It runs from a worktree too (no `.env` needed: the script writes one into its state folder).

| Command | Does |
| --- | --- |
| `deploy/throwaway-stack.sh -p PROJECT [-o OFFSET] up [--env K=V]... [--fixtures DIR] [--jaeger] [--no-build]` | build and start; `-p` is required and the name `voiceintake` (or `voiceintake_*`) is refused |
| `... seed [FILE...]` or `seed --tree DIR` | copy recordings (default `tests/fixtures/audio/*.mp3`) or a recorder tree into the fake recorder, then the real `vi transfer --device` in the cli container |
| `... transfer` | the real `vi transfer --device` for the fake recorder again, without adding files |
| `... wait [--timeout S] [--min-recordings N] [--allow-failed]` | poll `/api/stats` until the pipeline is idle; exit 1 on timeout or a failed recording |
| `... env` | print `E2E_BASE_URL`, `VI_LIVE_*` for the live suites: `eval "$(deploy/throwaway-stack.sh -p P env)"`, then `make test-live` or `make e2e` run against it |
| `... cli ARGS`, `... compose ARGS` | `vi` in its cli container; raw `docker compose` for that project only |
| `... fetch-model` | fill the shared cache `.throwaway/model-cache` from the live `model-cache` volume (mounted read-only) |
| `... down` | remove its containers, volumes, images and `.throwaway/<project>/`; never touches `voiceintake` |
| `make stack-up`, `make stack-down` | the same for `VI_STACK_PROJECT` (default `voiceintake-uat`, ports +10000; extra `.env` lines via `VI_STACK_ENV`) |
| `make fresh-run` | `voiceintake-fresh` (+13000), real STT and `LLM_PROVIDER=fake`: backfill, transfer (a duplicate and a copy), wait, trace check, a second transfer, then `make test-live` and `make e2e` against it (refuses unless the env names its own project), then `down`; needs the model in the cache. `FRESH_KEEP=1` leaves it up with Jaeger (UI `http://127.0.0.1:21080`). The CI `e2e` job and the gate run it |
| `make walkthrough` | `voiceintake-walk` (+12000) with `STT_ENGINE=fake`, `LLM_PROVIDER=fake`, `VI_ALLOW_FAKES=true` and the synthetic notes of `tests/fixtures/walkthrough/`; runs the Playwright specs of the human UAT steps (they decide and edit), then `down`. `WALKTHROUGH_KEEP=1` leaves it up for hands-on UAT (UI `http://127.0.0.1:20080`) |

- Projects in use: `voiceintake-uat` (+10000), `voiceintake-smoke` (`make compose-smoke`, +11000), `voiceintake-walk` (+12000),
  `voiceintake-fresh` (`make fresh-run`, +13000; CI uses it too). Pick another `-o` to run two side by side; `up` refuses one
  that puts a port at 32768 or above (the kernel's ephemeral range), and `throwaway-stack.sh -o N ports` lists them.
- Fakes need `VI_ALLOW_FAKES=true`, or every service refuses to start (ADR-0017). Fixture format: `src/voiceintake/stt/fake.py`.
- A real-STT stack needs the model in the shared cache: run `fetch-model` once per host. Otherwise its worker downloads ~490 MB
  on first start, and `make test-live` then needs `VI_LIVE_ALLOW_MODEL_DOWNLOAD=1` to accept the cold cache.
- Mutating `vi` commands and `down -v` are fine here; they are not on the live stack. Remove a stack when done.

## Stop

- `make compose-down` keeps data. `dc down -v` drops `pgdata` and `model-cache`: only on the user's explicit request.
- Root-owned files in `logs/`: tell the user to run `sudo chown -R "$USER" logs`; do not run it.

## Troubleshooting

| Symptom | Do |
| --- | --- |
| `.env not found`, or "set POSTGRES_PASSWORD in .env" | create it per Preconditions; `--env-file .env` was missing |
| `--wait` times out | `status.sh`, then `logs.sh migrate` (usually the password) and `logs.sh api` |
| Tag jobs `failed`, `auth_error` | key blank or rejected: set it, `--force-recreate api worker`, then Retry in the UI or `vi tag --all --pending-only` |
| `llm_key_configured` false after editing `.env` | the containers were not recreated |
| Jobs stay `queued` | `logs.sh worker`; first start downloads the model (~490 MB); "classifier could not be created" means a bad `LLM_PROVIDER` or `LLM_MODEL` |
| `alembic_version` differs from the head | the stack runs other code than the checkout, or `migrate` has not run: see UAT |
| Port in use | `ss -ltnp`; find the holder, do not kill it blindly |

More: `docs/runbook.md` (Setup, Tagging and review, Troubleshooting), `docs/walkthrough-m1.md` and `docs/walkthrough-m2.md`.
