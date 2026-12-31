## MODIFIED Requirements

### Requirement: Persistent state outside containers
`raw-data/`, `transcriptions/` and `logs/` SHALL be bind mounts from the project directory; PostgreSQL data SHALL be the named
volume `pgdata`. All SHALL survive `docker compose down` and image rebuilds. The STT model is part of the worker image, not
state: no service mounts a model cache, and the stack does not declare one (a `model-cache` volume left from an earlier version is
not touched).

#### Scenario: Rebuild
- **WHEN** the containers are rebuilt and restarted
- **THEN** all recordings, transcripts and DB state are still present, and the worker transcribes with the model from its image without any download

#### Scenario: Old model cache left alone
- **WHEN** the stack starts on a host that still has the `voiceintake_model-cache` volume from before this change
- **THEN** no service mounts it, `docker compose down` does not remove it, and the stack starts normally

### Requirement: Continuous integration
The repository SHALL carry a GitHub Actions workflow (`.github/workflows/ci.yml`, design D19) that runs in tiers: on every pull
request that is not a draft, the light jobs (Python lint and type check, Python tests against a PostgreSQL service container, UI
lint, tests and build, and the security scans); on pull requests into `main`, pushes to `main` and manual dispatch, also the heavy
jobs (the Docker image builds, compose smoke, end-to-end tests and image scans). Jobs that run the real STT model or need a live LLM key SHALL run only on manual dispatch. The heavy jobs that build the
`worker` image fetch its pinned model files at build time, through a build cache of their own, so a cache hit needs no download
from Hugging Face; `trivy-image` and `license-check-image` SHALL cover the `worker` image. Each milestone in `tasks.md` SHALL end
with CI green before its UAT gate. The `compare` image SHALL be built, scanned for vulnerabilities and checked for licences on the
pull request that adds it, and after that only when the comparison code, the `stt` code it imports, its Dockerfile, `pyproject.toml` or `uv.lock` changes, by a step-level path filter
inside the existing `docker-build` and `trivy-image` jobs, so the required check names do not change. The weekly scheduled and
manually dispatched security run SHALL build and scan the `compare` image whatever changed. `make images`, `make trivy-image`, `make license-check-image` and so `make pre-pr`
SHALL cover the `compare` and `worker` images.

#### Scenario: Pull request checks
- **WHEN** a commit is pushed to a pull request into a spec branch
- **THEN** the light jobs run and report status on the commit, without needing the recorder or an API key; no image is built and no model file is fetched

#### Scenario: Pull request into main
- **WHEN** a commit is pushed to a pull request into `main`
- **THEN** the heavy jobs run as well; only a job that builds the `worker` image fetches the pinned model files, and only on a build-cache miss

#### Scenario: Worker image scanned
- **WHEN** `make pre-pr` runs, or a heavy CI run builds the images
- **THEN** `vi-worker` is built, scanned by `trivy-image` and licence-checked as well as `vi-py`, `vi-ui` and the `compare` image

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
