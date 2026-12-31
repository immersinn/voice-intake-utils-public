# SPDX-License-Identifier: AGPL-3.0-or-later
.DEFAULT_GOAL := help
SHELL := /bin/bash

.PHONY: compare compare-seed compare-cli compare-smoke compare-publish help check lint typecheck test test-slow test-llm test-live test-e2e e2e walkthrough fresh-run stack-up stack-down diff-cover ui-check workflows secrets trivy-fs trivy-image license-check license-check-image spdx-check images hooks public-snapshot pre-pr openapi openapi-check compose-config compose-smoke compose-up compose-down host-install

help: ## List targets
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

check: lint typecheck test diff-cover ui-check openapi-check workflows secrets trivy-fs license-check spdx-check ## Everything CI runs except Semgrep and the image scan (run before a PR)

pre-pr: check ## Everything CI runs except Semgrep: check, then the image builds, then the image scan (phase gates)
	$(MAKE) images
	$(MAKE) trivy-image
	$(MAKE) license-check-image

lint: ## ruff check + format --check
	uv run ruff check .
	uv run ruff format --check .

typecheck: ## pyright
	uv run pyright

test: ## pytest with coverage (xml + term)
	uv run pytest --cov=voiceintake --cov-report=xml --cov-report=term

VI_STT_CACHE ?= $(CURDIR)/.stt-cache
export VI_STT_CACHE

test-slow: ## real Fluid Speech Pro run (fetches the ~2.6 GB pinned model into $VI_STT_CACHE/fluid-speech-pro, default .stt-cache, unless complete); no coverage gate, not in check
	python3 -I deploy/fetch-model.py --pins deploy/model-pins.json --dest "$(VI_STT_CACHE)/fluid-speech-pro"
	uv run pytest -m slow

test-llm: ## one live Claude API call through the worker's classifier (exported ANTHROPIC_API_KEY); not in check, CI dispatch only
	@test -n "$$ANTHROPIC_API_KEY" || { echo "test-llm: ANTHROPIC_API_KEY is not set (the test would only skip)" >&2; exit 1; }
	uv run pytest -m llm tests/live/test_live_llm_smoke.py

test-live: ## checks against a running stack (API, data folders, logs/otel/, cli container); live stack by default, a throwaway one via `eval "$(deploy/throwaway-stack.sh env)"`; in CI only in the e2e job
	uv run pytest -m live tests/live

test-e2e: ## the fake-device / fake-STT / fake-LLM end-to-end script (tests/e2e); no Docker, no network
	uv run pytest tests/e2e

e2e: ## Playwright against a running stack's UI (E2E_BASE_URL, default http://127.0.0.1:8080); in CI only in the e2e job
	cd ui && npm run test:e2e

walkthrough: ## UAT walkthrough: Playwright specs of the human UAT steps on its own throwaway stack (fake STT and LLM, synthetic notes); WALKTHROUGH_KEEP=1 leaves it up; in CI in the e2e job
	bash deploy/walkthrough.sh

fresh-run: ## the stack from scratch on its own throwaway project (real STT, fake LLM): backfill, transfer, wait, checks, test-live, e2e; FRESH_KEEP=1 leaves it up; the CI e2e job and the gate run this
	bash deploy/fresh-run.sh

stack-up: ## Start a throwaway stack (VI_STACK_PROJECT, default voiceintake-uat; ports +10000; extra .env lines via VI_STACK_ENV); see deploy/throwaway-stack.sh
	bash deploy/throwaway-stack.sh up

stack-down: ## Remove the throwaway stack's containers, volumes, images and .throwaway/<project>/ (never the live stack)
	bash deploy/throwaway-stack.sh down

SPEC_BRANCH ?= spec/add-voiceintake-initial-scope

diff-cover: test ## 95 % coverage on changed lines vs the spec branch (else origin/main)
	@for base in origin/$(SPEC_BRANCH) origin/main; do \
	  if git rev-parse --verify --quiet $$base >/dev/null; then break; fi; base=; \
	done; \
	if [ -z "$$base" ]; then \
	  base=$$(git rev-list --max-parents=0 HEAD | tail -n1); \
	  echo "note: neither origin/$(SPEC_BRANCH) nor origin/main found, comparing against the first commit $$base"; \
	fi; \
	echo "diff-cover base: $$base"; \
	uv run diff-cover coverage.xml --compare-branch=$$base --fail-under=95

ui-check: ## eslint, tsc, Vitest with coverage, vite build
	cd ui && npm run lint && npm run typecheck && npm run test:ci && npm run build

# Scanners: the local binary if installed, else the pinned Docker image (same versions as CI and the dev container).
GITLEAKS_VERSION := 8.30.1
TRIVY_VERSION := 0.76.2
ACTIONLINT_VERSION := 1.7.12
GITLEAKS_IMAGE := ghcr.io/gitleaks/gitleaks:v$(GITLEAKS_VERSION)
TRIVY_IMAGE := aquasec/trivy:$(TRIVY_VERSION)
ACTIONLINT_IMAGE := rhysd/actionlint:$(ACTIONLINT_VERSION)
SEVERITY := HIGH,CRITICAL
FS_SCANNERS := vuln,misconfig
# The images run as root; git refuses a repository owned by another uid unless it is marked safe. In a worktree `.git` is a
# file pointing at the main clone's .git, so that directory is mounted too (nested inside $(PWD) for a plain checkout).
GIT_COMMON_DIR := $(shell git rev-parse --path-format=absolute --git-common-dir)
GITLEAKS_DOCKER_FLAGS := -v "$(GIT_COMMON_DIR):$(GIT_COMMON_DIR)" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*'
TRIVY_DOCKER_FLAGS := -v trivy-cache:/root/.cache/
TRIVY_IMAGE_DOCKER_FLAGS := $(TRIVY_DOCKER_FLAGS) -v /var/run/docker.sock:/var/run/docker.sock
GITLEAKS_ARGS := --config .gitleaks.toml --redact --no-banner --exit-code 1

# $(call run-scanner,<tool>,<image>,<extra docker flags>,<arguments>)
# The repository is mounted at its own host path and is the working directory in Docker, so relative paths work in both
# branches and absolute paths inside the tree (a worktree's .git file, symlinks) resolve the same way as on the host.
define run-scanner
if command -v $(1) >/dev/null 2>&1; then $(1) $(4); else docker run --rm -v "$(PWD):$(PWD)" -w "$(PWD)" $(3) $(2) $(4); fi
endef

workflows: ## actionlint over .github/workflows (shellcheck included) + deploy/ci-consistency.py (pins, required checks)
	@$(call run-scanner,actionlint,$(ACTIONLINT_IMAGE),,)
	python3 deploy/ci-consistency.py

secrets: ## gitleaks over the git history and the working tree
	@$(call run-scanner,gitleaks,$(GITLEAKS_IMAGE),$(GITLEAKS_DOCKER_FLAGS),git $(GITLEAKS_ARGS) .)
	@$(call run-scanner,gitleaks,$(GITLEAKS_IMAGE),$(GITLEAKS_DOCKER_FLAGS),dir $(GITLEAKS_ARGS) .)

public-snapshot: ## Build the public snapshot of COMMIT (default HEAD) into .throwaway/public-snapshot/, checked and scanned; nothing is pushed
	rm -rf .throwaway/public-snapshot
	@GITLEAKS_IMAGE="$(GITLEAKS_IMAGE)" deploy/publish/check-snapshot.sh .throwaway/public-snapshot "$(or $(COMMIT),HEAD)"

trivy-fs: ## trivy fs: vulnerabilities and misconfigurations, HIGH/CRITICAL, exit 1 on findings
	@$(call run-scanner,trivy,$(TRIVY_IMAGE),$(TRIVY_DOCKER_FLAGS),fs --scanners $(FS_SCANNERS) --severity $(SEVERITY) --exit-code 1 --ignorefile .trivyignore.yaml .)

license-check: ## Dependency licences (Python runtime and dev, npm) against security/licenses.toml (AGPL-3.0 compatibility); needs ui/node_modules and uv
	python3 deploy/license-check.py

spdx-check: ## Every hand-written code file starts with the SPDX-License-Identifier header (`python3 deploy/spdx-check.py --fix` adds it)
	python3 deploy/spdx-check.py

license-check-image: ## Python and Node packages inside vi-py:ci, vi-worker:ci, vi-ui:ci and vi-compare:ci against the same policy (run `make images` first; in `pre-pr`)
	python3 deploy/license-check.py --image vi-py:ci --image vi-worker:ci --image vi-ui:ci --image vi-compare:ci

trivy-image: ## trivy image on vi-py:ci, vi-worker:ci, vi-ui:ci and vi-compare:ci with the CI flags (run `make images` first; in `pre-pr`, not `check`)
	@for img in vi-py:ci vi-worker:ci vi-ui:ci vi-compare:ci; do \
	  $(call run-scanner,trivy,$(TRIVY_IMAGE),$(TRIVY_IMAGE_DOCKER_FLAGS),image --scanners vuln --ignore-unfixed --severity $(SEVERITY) --exit-code 1 --ignorefile .trivyignore.yaml $$img) || exit 1; \
	done

images: ## Build vi-py:ci, vi-worker:ci, vi-ui:ci and vi-compare:ci fresh (--pull, new OS_REFRESH); fails if vi-py:ci can import torch, transformers or faster_whisper or holds a model, or vi-worker:ci lacks the pinned one
	docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/py.Dockerfile -t vi-py:ci .
	docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/py.Dockerfile --target worker -t vi-worker:ci .
	docker run --rm vi-py:ci sh -c 'test ! -e /opt/models || test -z "$$(ls -A /opt/models)"' || { echo "vi-py:ci holds files under /opt/models/" >&2; exit 1; }
	@rev=$$(python3 -c "import json; print(json.load(open('deploy/model-pins.json'))['revision'])"); \
	  got=$$(docker run --rm vi-worker:ci cat /opt/models/fluid-speech-pro/.complete | tr -d '\n'); \
	  [ "$$got" = "$$rev" ] || { echo "vi-worker:ci marker '$$got' is not the pinned revision '$$rev'" >&2; exit 1; }; \
	  echo "vi-worker:ci carries the model at revision $$rev"
	docker run --rm vi-py:ci python -c "import importlib.util as u, sys; f = [m for m in ('torch', 'transformers', 'faster_whisper') if u.find_spec(m)]; print('comparison packages in vi-py:ci:', f or 'none'); sys.exit(1 if f else 0)"
	docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/ui.Dockerfile -t vi-ui:ci .
	docker build --pull --build-arg OS_REFRESH=$$(date +%s) -f deploy/compare.Dockerfile --build-arg GIT_COMMIT=$$(git rev-parse HEAD) -t vi-compare:ci .

hooks: ## Install the pre-commit and commit-msg hooks (pre-commit) and the native pre-push guard
	uv run pre-commit install --install-hooks --hook-type pre-commit --hook-type commit-msg
	install -m 755 deploy/git-hooks/pre-push "$$(git rev-parse --git-path hooks)/pre-push"
	@echo "pre-push guard installed (blocks pushes to main and spec/*)"

openapi-check: ## Regenerate ui/openapi.json and the typed client in place; fail if that changes the committed files (CI drift check)
	uv run python -m voiceintake.api.openapi_export > ui/openapi.json
	cd ui && npm run generate:api
	git diff --exit-code -- ui/openapi.json ui/src/api/schema.d.ts

openapi: ## Regenerate ui/openapi.json from the FastAPI app and the typed UI client from it
	uv run python -m voiceintake.api.openapi_export > ui/openapi.json
	cd ui && npm run generate:api

# Compose stack (deploy/compose.yaml resolves paths against deploy/, so pass the root .env explicitly).
COMPOSE := docker compose -f deploy/compose.yaml --env-file .env

compose-config: ## Render deploy/compose.yaml with every profile (needs .env)
	$(COMPOSE) --profile tools --profile tracing config -q

# Stacks refresh the images' OS-upgrade layer once a day (VI_OS_REFRESH, round 5 F5); `make images` does it per build.
compose-up: ## Build and start the stack, wait for health (needs .env)
	VI_OS_REFRESH=$$(date +%Y-%m-%d) $(COMPOSE) up -d --build --wait

compose-down: ## Stop the stack (keeps volumes)
	$(COMPOSE) down

# `make compare ARGS="models"`: the first word of ARGS decides network access (only fetch-models may go online).
compare: ## Run `vi compare ARGS` in the vi-compare container (profile compare; builds the image if needed; offline except for `fetch-models`)
	VI_GIT_COMMIT=$$(git rev-parse HEAD) VI_OS_REFRESH=$$(date +%Y-%m-%d) HF_HUB_OFFLINE=$(if $(filter fetch-models,$(firstword $(ARGS))),0,1) $(COMPOSE) --profile compare run --rm --build compare vi compare $(ARGS)

compare-seed: ## Seed the compare model cache from a host folder (SEED=<dir>, mounted read-only at /seed), then download what it lacks
	@[ -n "$(SEED)" ] && [ -d "$(SEED)" ] || { echo "compare-seed: SEED=<host dir> is required and must be a directory" >&2; exit 1; }
	VI_GIT_COMMIT=$$(git rev-parse HEAD) VI_OS_REFRESH=$$(date +%Y-%m-%d) HF_HUB_OFFLINE=0 $(COMPOSE) --profile compare run --rm --build -v "$$(realpath "$(SEED)")":/seed:ro compare vi compare fetch-models --seed-from /seed

compare-cli: ## Run `vi compare ARGS` in the cli container (profile tools; for commands that need no models, e.g. sample or report)
	$(COMPOSE) --profile tools run --rm cli vi compare $(ARGS)

compare-smoke: ## One real candidate model on the three committed fixture recordings, on its own throwaway project (manual; ~2.5 GB model download unless VI_COMPARE_STT_CACHE is warm; COMPARE_SEED=<dir> seeds it; COMPARE_SMOKE_KEEP=1 leaves the stack up)
	bash deploy/compare-smoke.sh

COMPARE_PUBLISH_DEST ?= docs/evaluations/transcription
compare-publish: ## Copy comparisons/RUN/report-aggregate.md to DEST/RUN.md on the host (RUN=<run uuid>; DEST default docs/evaluations/transcription/)
	@RUN='$(RUN)'; DEST='$(or $(DEST),$(COMPARE_PUBLISH_DEST))'; \
	[ -n "$$RUN" ] || { echo "compare-publish: RUN=<run_id> is required" >&2; exit 1; }; \
	echo "$$RUN" | grep -Eq '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$$' || { echo "compare-publish: RUN must be a run id (UUID)" >&2; exit 1; }; \
	src="comparisons/$$RUN/report-aggregate.md"; \
	[ -f "$$src" ] || { echo "compare-publish: $$src not found (run the report first)" >&2; exit 1; }; \
	mkdir -p "$$DEST" && cp "$$src" "$$DEST/$$RUN.md" && echo "published $$DEST/$$RUN.md"

compose-smoke: ## Cold start, health checks, restart keeps state, then down -v; always its own throwaway project voiceintake-smoke (needs Docker, not .env)
	bash deploy/compose-smoke.sh

host-install: ## Install the systemd user trigger for the recorder (deploy/install-host.sh)
	bash deploy/install-host.sh

# GitHub pull request helpers (deploy/gh/, skill github-pr). Conveniences for humans: the skill pre-approves the scripts, not
# these targets. PR defaults to the current branch's pull request; PR_ARGS passes extra flags to the script (for example
# PR_ARGS="--copilot --timeout 900"). PR and PR_ARGS are handed over as environment variables and expanded by the recipe's
# shell as data (never as shell syntax), and each script refuses a PR that is not all digits.
.PHONY: pr-state pr-watch pr-copilot pr-threads
PR ?=
PR_ARGS ?=
# GNU make has no bare target-specific "export NAME" (only "export NAME = value"), so the export is global; only these recipes read them.
export PR PR_ARGS

pr-state: ## Branch, push, PR, check and Copilot state as key: value lines (PR=<n>)
	@deploy/gh/pr-state.sh $${PR:+"$$PR"} $$PR_ARGS

pr-watch: ## Wait for CI on the PR head, then print the table and failed logs; run in the background (PR=<n> PR_ARGS=--copilot)
	@deploy/gh/pr-watch.sh $${PR:+"$$PR"} $$PR_ARGS

pr-copilot: ## Request a Copilot review if the head is pushed and green; writes to GitHub (PR=<n> PR_ARGS=--dry-run)
	@deploy/gh/pr-copilot.sh $${PR:+"$$PR"} $$PR_ARGS

pr-threads: ## Unresolved review threads and Copilot's "previously missed" findings (PR=<n> PR_ARGS=--all)
	@deploy/gh/pr-threads.sh $${PR:+"$$PR"} $$PR_ARGS
