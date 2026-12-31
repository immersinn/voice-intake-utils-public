# Security ignore index

Accepted findings live in the scanning tool's own ignore mechanism, never in a shared blanket list. Every entry has a reason and an
expiry of at most 30 days; renew it deliberately or fix the finding. "Localhost only, single user" is an acceptable reason, but it is
never an automatic downgrade: say why the specific finding is not reachable or not harmful.

| Tool | Where | Entry format |
| --- | --- | --- |
| Trivy (vulnerabilities, misconfigurations) | `.trivyignore.yaml` | `id`, `statement` (reason), `expired_at` (at most 30 days out); Trivy reports the finding again after expiry |
| Semgrep | inline comment, or `.semgrepignore` for paths | `# nosemgrep: <rule-id> -- <reason>`; `.semgrepignore` only excludes non-code paths (`openspec/`, `docs/`, data dirs, build output) |
| ruff `S` rules | inline comment | `# noqa: S### -- <reason>` |
| gitleaks | `.gitleaks.toml` | allowlist by path or regex with a description; allowlists `.env.example` (placeholders), git-ignored `.env` and `.env.*` (the `dir` scan walks ignored files; `deploy/ci-consistency.py` fails when git tracks one) and generated trees (`node_modules`, `.venv`, `ui/dist`, `coverage`, `htmlcov`, `model-cache`) |
| Coverage | inline comment | `# pragma: no cover -- <reason>`, reviewed at each milestone gate |

List every active entry below with its expiry, so the weekly scan and each gate can check them.

## Active entries

| Tool | Id | Where | Reason (short) | Expires |
| --- | --- | --- | --- | --- |
| Trivy image | CVE-2026-78661 | `.trivyignore.yaml` | `golang.org/x/net/html` in the caddy binary; no Caddy release with the fix yet; static files and `/api` proxy on localhost only | 2027-01-12 |
| Trivy image | CVE-2026-97054 | `.trivyignore.yaml` | Go stdlib `MaxBytesReader` in the caddy binary (Go 1.27.3); no Caddy release with Go 1.27.4 yet; our Caddyfile sets no `request_body` limit, localhost only | 2027-01-12 |
| Trivy image | CVE-2026-116591 | `.trivyignore.yaml` | `klauspost/compress` zstd decoder in the caddy binary (v1.20.1); no Caddy release with 1.20.2 yet; our Caddyfile only gzip-encodes responses and never decodes zstd, localhost only | 2027-01-10 |
| Trivy image | CVE-2026-97050 | `.trivyignore.yaml` | Go stdlib `encoding/json` legacy-error DoS in the caddy binary (Go 1.27.3); no Caddy release built with 1.27.5 yet; Caddy decodes JSON only for its own config (admin endpoint unpublished), proxies `/api` bodies undecoded, localhost only | 2027-01-12 |
| Trivy image | CVE-2026-97044 | `.trivyignore.yaml` | IDNA hostname conversion in the caddy binary (Go 1.27.3); no Caddy release with Go 1.27.5 yet; Host is only compared with two fixed names, localhost only | 2027-01-15 |
| Trivy image | CVE-2026-97047 | `.trivyignore.yaml` | ReverseProxy trailers from a malicious backend; our only backend is our own API, which sends no trailers | 2027-01-15 |
| Trivy image | CVE-2026-97048 | `.trivyignore.yaml` | RFC 2231 header parsing allocations; our Caddyfile parses no forms or multipart bodies, backend is our own API, localhost only | 2027-01-15 |
| Trivy image | CVE-2026-97049 | `.trivyignore.yaml` | long Content-Disposition kept in memory in multipart parsing; no multipart parsing or uploads anywhere, localhost only | 2027-01-15 |
| Trivy image | CVE-2026-97053 | `.trivyignore.yaml` | net/http client through an https:// proxy; Caddy's only client goes to http://api:8000 and no proxy is set | 2027-01-15 |
| Trivy fs | CVE-2026-120506 | `.trivyignore.yaml` | orjson 3.13.0, no fixed release; only langsmith tracing (forced off in `deploy/compose.yaml`) and the unused langgraph-sdk client call it | 2027-01-28 |
| Trivy fs | CVE-2026-111182 | `.trivyignore.yaml` | orjson 3.13.0, no fixed release; only langsmith tracing (forced off in `deploy/compose.yaml`) and the unused langgraph-sdk client call it | 2027-01-28 |
| Trivy fs | CVE-2026-111186 | `.trivyignore.yaml` | orjson 3.13.0, no fixed release; only langsmith tracing (forced off in `deploy/compose.yaml`) and the unused langgraph-sdk client call it | 2027-01-28 |
| ruff S603, S607 | `lsblk` call | `src/voiceintake/transfer/device.py` | fixed argv, no shell; the argument comes from `/proc/self/mountinfo`, not from user input; `lsblk` resolved from `PATH` on purpose (host or container) | 2026-12-15 (re-justified at each gate) |
| ruff S108 | `/tmp/vi-worker-alive` | `src/voiceintake/worker/__main__.py` | container-local liveness file for the compose healthcheck; only the worker writes it | 2026-12-15 (re-justified at each gate) |
| ruff S101 | `assert` on span context | `src/voiceintake/telemetry.py` | type narrowing on a finished span, which always has a context; not a security check | 2026-12-15 (re-justified at each gate) |
| ruff S101 | `assert recording is not None` | `src/voiceintake/worker/commands.py` | type narrowing after the explicit not-found check just above it; not a security check | 2026-12-15 (re-justified at each gate) |
| Semgrep | `dangerous-subprocess-use-tainted-env-args` | `tests/live/stack.py` (`compose`) | `docker compose` argv list, no shell; the `VI_LIVE_*` project and compose-file values are checked at import (Compose project-name pattern, existing files, no leading `-`) and come from the tester's own environment; test-only, never shipped | 2026-12-15 (re-justified at each gate) |
| ruff S603 | `trivy` run (`deploy/license-check.py:152`) | `deploy/license-check.py` | fixed argv list, no shell; the Trivy image tag comes from the pinned Makefile version and the mounted paths from the repo checkout; developer and CI tool, never shipped | 2026-12-15 (re-justified at each gate) |
| ruff S603, S607 | `git` run (`deploy/spdx-check.py:67-68`) | `deploy/spdx-check.py` | fixed argv list, no shell; `git` resolved from `PATH` on purpose; the only variable is the repo root; developer and CI tool, never shipped | 2026-12-15 (re-justified at each gate) |
| ruff S603 | `uv sync` run (`deploy/license-check.py:218`) | `deploy/license-check.py` | fixed argv list, no shell, into a temporary venv; `uv` resolved with `shutil.which`; developer and CI tool, never shipped | 2026-12-15 (re-justified at each gate) |
| ruff S603 | `git` run (`deploy/ci-consistency.py`, `_git`) | `deploy/ci-consistency.py` | fixed argv, no shell, `git` resolved with `shutil.which`; the only variable is the repo root; developer and CI tool, never shipped | 2026-12-15 (re-justified at each gate) |
| ruff S105, S107, S108, S603, S607 | test-only sites | `tests/conftest.py`, `tests/test_worker.py`, `tests/test_telemetry.py`, `tests/api/test_api_system.py`, `tests/live/stack.py`, `tests/worker/test_real_audio.py`, `tests/test_transcript_files.py`, `tests/test_ci_consistency.py`, `tests/test_preflight_script.py`, `tests/test_throwaway_ports.py`, `tests/test_transcript_digest.py`, `tests/test_pr_watch.py`, `tests/test_planning_only.py`, `tests/test_hooks.py`, `tests/test_review_record.py` | throwaway test-container credentials and fake keys; the documented healthcheck path; `docker` and the current interpreter run with fixed argv, no shell; never shipped in an image | 2026-12-15 (re-justified at each gate) |
| ruff S603, S607 | `git` and `gh` runs (`deploy/review-record.py`, `run`; `.claude/hooks/review_target.py`, `_git`; `.claude/hooks/after_rebase.py`, `git` and `is_ancestor`; `.claude/hooks/form_check.py`, `project_roots`) | `deploy/review-record.py`, `.claude/hooks/` | fixed argv lists, no shell; `git` and `gh` resolved from `PATH` on purpose; the only variables are refs, paths and a PR number checked by the script; developer tooling and Claude Code hooks, never shipped | 2026-12-15 (re-justified at each gate) |

## Running the scans locally

- `make secrets` runs gitleaks over the tree and history (local `gitleaks` binary if installed, otherwise the Docker image).
- `make trivy-fs` runs `trivy fs` for vulnerabilities and misconfigurations at HIGH and CRITICAL, exit 1 on findings (local `trivy`
  binary if installed, otherwise the Docker image).
- `make trivy-image` runs `trivy image` on both images with the CI flags (vulnerabilities only, `--ignore-unfixed`, same ignore file); run `make images`
  first. It is not part of `make check` but is part of `make pre-pr`, which is required at phase gates, and is the quickest way to reproduce a red `trivy-image` job. The Makefile, the Trivy
  GitHub action and the dev container pin the same Trivy and gitleaks versions; the vulnerability database still refreshes daily,
  so a finding can appear in CI before it appears locally.
- `make check` runs gitleaks and `trivy fs` as part of the local CI subset. Semgrep runs in CI only; the image scan runs locally through `make pre-pr`.

## Image scan scope

`trivy-image` scans vulnerabilities only (`scanners: vuln`): Trivy's secret scanner flags string literals inside vendored
third-party source (for example the Anthropic SDK), and gitleaks owns secrets in this repository. The blocking scan runs with
`--ignore-unfixed` (round 6 Q1, option c): a base-image CVE that Debian, Alpine or the upstream project has not fixed cannot be
acted on here and would block every merge. This is the one documented exception to the "ignore-file entries only" rule (design
D30) and is limited to the image scan; `trivy fs` on `uv.lock` and `package-lock.json` stays strict. To keep the unfiltered
picture visible, on the weekly schedule (and `workflow_dispatch`) the `trivy-image` job runs two extra non-failing steps that
list, per image, the HIGH/CRITICAL findings the filter hid (accepted entries stay hidden) in the job summary. A finding that has a fix upstream but not yet in the image we consume
(for example a Go module inside the caddy binary) is still blocking and goes through `.trivyignore.yaml` with expiry. The Python
runtime image runs `apt-get upgrade` and removes pip (uv builds the venv; pip's vendored msgpack and urllib3 were the only Python
findings). The UI runtime image runs `apk upgrade` in its `OS_REFRESH` layer to pick up Alpine security fixes (BusyBox, OpenSSL;
issue #36) not yet in the Caddy base image.

## Where CI findings appear

The repository is private, so there is no SARIF upload or code-scanning tab.

- Job logs and job summaries of `.github/workflows/security.yml` (gitleaks, Semgrep, `trivy-fs`, `trivy-image`) and of `ci.yml`
  (changed-line and total coverage in `py-test`).
- Artifacts: `coverage-py` (`coverage.xml`) from `py-test`.
- The weekly scan (Tuesday 06:00 UTC) opens or updates a GitHub issue titled "Weekly security scan failed <date>" when any
  security job fails.
