## ADDED Requirements

Shared names (config keys, service names) are defined in design D18 and used verbatim here.

### Requirement: Single Compose stack
The system SHALL run as one Docker Compose project (`deploy/compose.yaml`) with services `postgres`, `migrate` (one-shot), `api`,
`worker`, `ui`, `otel-collector`, `cli` (profile `tools`, one-shot) and `jaeger` (profile `tracing`). `docker compose up -d` on a
clean checkout with a valid `.env` SHALL bring up a working system without either profile. All published ports SHALL bind to
`127.0.0.1` only.

#### Scenario: Cold start
- **WHEN** `docker compose up -d` runs on a clean checkout with a valid `.env`
- **THEN** `postgres`, `api`, `worker`, `ui` and `otel-collector` report healthy, `migrate` has exited 0, the three seed categories exist, and `GET /health` returns `db: ok`

#### Scenario: Profiles
- **WHEN** the stack starts without `--profile tracing`
- **THEN** `jaeger` is not started and telemetry still reaches `logs/otel/`

### Requirement: Persistent state outside containers
`raw-data/`, `transcriptions/` and `logs/` SHALL be bind mounts from the project directory; PostgreSQL data and the STT model cache
SHALL be named volumes (`pgdata`, `model-cache`). All SHALL survive `docker compose down` and image rebuilds.

#### Scenario: Rebuild
- **WHEN** the containers are rebuilt and restarted
- **THEN** all recordings, transcripts, DB state and cached model weights are still present, and the model is not re-downloaded

### Requirement: CLI entry points
The system SHALL provide a `vi` CLI with `transfer`, `transcribe`, `tag`, `status`, `backfill` and `archive-map` commands. It SHALL be
runnable inside the container (`docker compose run --rm cli vi ...`) and SHALL share the same code and database as the API.
`vi status` SHALL print the same per-stage counts as `GET /stats` and list failed recordings with their error codes.

#### Scenario: CLI and API agree
- **WHEN** the user runs `vi transcribe --pending`
- **THEN** jobs are processed and are visible on the UI status page

#### Scenario: Status from the CLI
- **WHEN** the user runs `vi status`
- **THEN** the printed counts equal `GET /stats`

### Requirement: Recorder access from containers
The `cli` service SHALL bind-mount `/run/media/<user>` with `bind-propagation: rslave` so devices mounted on the host after the
container starts are visible. It SHALL run as the host user's uid:gid (`HOST_UID`, `HOST_GID`, default 1000:1000) so it can read,
rename and create files on the vfat device, and SHALL handle mount paths that contain spaces.

#### Scenario: Hot-plug visibility
- **WHEN** the recorder is plugged in after the stack has started
- **THEN** a `docker compose run --rm cli vi transfer` can access `/run/media/<user>/IC RECORDER/REC_FILE` without restarting anything

### Requirement: Host-side device trigger
The host SHALL have a systemd **user** `.path` unit (`PathExists=` on the mount directory `<mount>`, not on `<mount>/REC_FILE`:
inotify does not report the mount that brings `REC_FILE`) that starts `voiceintake-transfer.service`. That service SHALL wait for
`<mount>/REC_FILE` for up to 30 s (polling every `TRIGGER_POLL_S`, default 5 s), then run
`docker compose run --rm cli vi transfer --device <mount>`, or log that `REC_FILE` never appeared and skip the transfer; either way it
SHALL then stay running until `<mount>` disappears (same poll), so that the `.path` unit does not re-fire while the recorder remains
plugged in and fires again on the next plug-in. Both units SHALL be installed by `deploy/install-host.sh`, which SHALL also verify that the
host's mount propagation is `shared`. A udev rule using `SYSTEMD_USER_WANTS` is the documented fallback. Unmount or removal SHALL NOT
cause errors beyond aborting any in-flight run.

#### Scenario: Install trigger
- **WHEN** the user runs `deploy/install-host.sh`
- **THEN** plugging in the recorder starts a transfer within about 30 s, as shown by a new transfer run in the status page

#### Scenario: Volume with the label but no REC_FILE
- **WHEN** a volume mounts at `<mount>` and `<mount>/REC_FILE` does not appear within 30 s
- **THEN** the service logs that `REC_FILE` was not found, starts no transfer, and exits 0 once `<mount>` disappears

#### Scenario: No re-fire while plugged in
- **WHEN** a transfer run finishes and the recorder stays plugged in for an hour
- **THEN** no second transfer run is started

#### Scenario: Second plug-in
- **WHEN** the recorder is unplugged and plugged in again
- **THEN** a new transfer run starts

### Requirement: Continuous integration
The repository SHALL carry a GitHub Actions workflow (`.github/workflows/ci.yml`, design D19) that runs on every push and pull request:
Python lint and type check, Python tests against a PostgreSQL service container, UI lint, tests and build, and both Docker image
builds. Jobs that need the real STT model or a live LLM key SHALL run only on manual dispatch. Each milestone in `tasks.md` SHALL end
with CI green before its UAT gate.

#### Scenario: Pull request checks
- **WHEN** a commit is pushed to a pull request
- **THEN** the lint, test, build and Docker jobs run and report status on the commit, without needing the recorder, the model download or an API key

### Requirement: Secrets and configuration
Secrets (`ANTHROPIC_API_KEY`, `POSTGRES_PASSWORD`) SHALL come from `.env` and SHALL NOT be committed (`.env.example` is). Every tunable
listed in design D18 SHALL be environment-configurable with the documented default, and `GET /config` SHALL return the non-secret
effective values.

#### Scenario: Missing secret
- **WHEN** `ANTHROPIC_API_KEY` is absent
- **THEN** the stack still starts, transfer and transcription work, `GET /health` reports `llm_key_configured: false`, and `tag` jobs fail with `auth_error`
