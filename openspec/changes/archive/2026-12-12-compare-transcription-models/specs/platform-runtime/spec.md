## MODIFIED Requirements

### Requirement: Single Compose stack
The system SHALL run as one Docker Compose project (`deploy/compose.yaml`) with services `postgres`, `migrate` (one-shot), `api`,
`worker`, `ui`, `otel-collector`, `cli` (profile `tools`, one-shot), `jaeger` (profile `tracing`) and `compare` (profile `compare`,
one-shot, built from its own image). `docker compose up -d` on a clean checkout with a valid `.env` SHALL bring up a working system
without any profile. All published ports SHALL bind to `127.0.0.1` only.

#### Scenario: Cold start
- **WHEN** `docker compose up -d` runs on a clean checkout with a valid `.env`
- **THEN** `postgres`, `api`, `worker`, `ui` and `otel-collector` report healthy, `migrate` has exited 0, the three seed categories exist, and `GET /health` returns `db: ok`

#### Scenario: Profiles
- **WHEN** the stack starts without `--profile tracing`
- **THEN** `jaeger` is not started and telemetry still reaches `logs/otel/`

#### Scenario: Compare profile is opt-in
- **WHEN** the stack starts without `--profile compare`
- **THEN** the `compare` service is not started, and `docker compose config` without the profile lists no `compare` image to build

#### Scenario: Compare service is hardened like the others
- **WHEN** the `compare` service's rendered configuration is inspected
- **THEN** it has `cap_drop: [ALL]` and `no-new-privileges`, no `env_file`, and its image name and cache location come from `VI_IMAGE_COMPARE` and a `VI_*` cache variable

### Requirement: CLI entry points
The system SHALL provide a `vi` CLI with `transfer`, `transcribe`, `tag`, `status`, `backfill`, `archive-map` and `compare`
commands. It SHALL be runnable inside the container (`docker compose run --rm cli vi ...`) and SHALL share the same code and
database as the API. `vi status` SHALL print the same per-stage counts as `GET /stats` and list failed recordings with their error
codes. The `cli` service SHALL mount `comparisons/` read-write (through a `VI_*` variable), for `vi compare sample`, `tag` and
`signals`; the commands that need torch run in the `compare` service instead.

#### Scenario: CLI and API agree
- **WHEN** the user runs `vi transcribe --pending`
- **THEN** jobs are processed and are visible on the UI status page

#### Scenario: Status from the CLI
- **WHEN** the user runs `vi status`
- **THEN** the printed counts equal `GET /stats`

#### Scenario: Compare output directory in the cli service
- **WHEN** `vi compare sample` runs in the `cli` service
- **THEN** it writes `comparisons/<run_id>/sample.json` on the host, and `raw-data/` and `transcriptions/` stay unchanged

#### Scenario: Compare commands without a mount
- **WHEN** the `comparisons/` directory is not mounted into `cli`
- **THEN** `vi compare sample` exits 2 and writes nothing

### Requirement: Continuous integration
The repository SHALL carry a GitHub Actions workflow (`.github/workflows/ci.yml`, design D19) that runs on every push and pull request:
Python lint and type check, Python tests against a PostgreSQL service container, UI lint, tests and build, and both Docker image
builds. Jobs that need the real STT model or a live LLM key SHALL run only on manual dispatch. Each milestone in `tasks.md` SHALL end
with CI green before its UAT gate. The `compare` image SHALL be built, scanned for vulnerabilities and checked for licences on the
pull request that adds it, and after that only when the comparison code, the `stt` code it imports, its Dockerfile, `pyproject.toml` or `uv.lock` changes, by a step-level path filter
inside the existing `docker-build` and `trivy-image` jobs, so the required check names do not change. The weekly scheduled and
manually dispatched security run SHALL build and scan the `compare` image whatever changed. `make images`, `make trivy-image`, `make license-check-image` and so `make pre-pr`
SHALL cover the `compare` image.

#### Scenario: Pull request checks
- **WHEN** a commit is pushed to a pull request
- **THEN** the lint, test, build and Docker jobs run and report status on the commit, without needing the recorder, the model download or an API key

#### Scenario: Compare image on a comparison change
- **WHEN** a pull request changes the comparison code, `src/voiceintake/stt/`, `deploy/compare.Dockerfile`, `pyproject.toml` or `uv.lock`
- **THEN** the `docker-build` and `trivy-image` jobs build and scan the `compare` image, and a finding that is not fixed or accepted with a reason and an expiry fails the job

#### Scenario: Compare image skipped on other changes
- **WHEN** a pull request touches only the UI or the tagging code
- **THEN** the compare steps are skipped, the jobs still report success, and the required check names are unchanged

#### Scenario: Weekly scan covers an unchanged compare image
- **WHEN** the scheduled security run starts and no commit since the last run touched any of the compare image's inputs
- **THEN** `trivy-image` builds and scans the `compare` image as well as `vi-py` and `vi-ui`, and a new unaccepted finding fails the job and opens the scheduled-failure issue

#### Scenario: Pre-PR gate covers the compare image
- **WHEN** `make pre-pr` runs
- **THEN** the `compare` image is built, scanned and licence-checked as well as `vi-py` and `vi-ui`

### Requirement: Secrets and configuration
Secrets (`ANTHROPIC_API_KEY`, `POSTGRES_PASSWORD`) SHALL come from `.env` and SHALL NOT be committed (`.env.example` is). Every tunable
listed in design D18 SHALL be environment-configurable with the documented default, and `GET /config` SHALL return the non-secret
effective values. `COMPARE_THREADS` (default 12, the thread count of the comparison models) SHALL be one of those tunables. Fixed
lists and limits of the comparison (the candidate limit, the glossary, the class names) are constants in code, not settings.

#### Scenario: Missing secret
- **WHEN** `ANTHROPIC_API_KEY` is absent
- **THEN** the stack still starts, transfer and transcription work, `GET /health` reports `llm_key_configured: false`, and `tag` jobs fail with `auth_error`

#### Scenario: Compare threads in the config
- **WHEN** `COMPARE_THREADS=8` is set and the stack starts
- **THEN** `GET /config` returns `COMPARE_THREADS` as 8, and with it unset returns 12

#### Scenario: Invalid compare threads
- **WHEN** `COMPARE_THREADS=0` or a non-number is set
- **THEN** settings validation rejects it and names the key

#### Scenario: Compare service has no secrets
- **WHEN** the `compare` service starts
- **THEN** its environment holds neither `ANTHROPIC_API_KEY` nor `POSTGRES_PASSWORD`
