# Security

Status: implemented (M1, M2, M3, M4)

The threat model of VoiceIntake, written in milestone 4 (task 10.4) after a review of the finished code. It describes what is protected, where the trust boundaries are, what leaves the machine, and which risks remain by design. Scanner policy and the accepted findings are in `security/README.md`; the CI jobs are in `docs/architecture/physical.md`.

Scope and posture: a local, single-user pipeline on one Linux workstation. The stack listens on `127.0.0.1` only, has no accounts and no authentication on the API, and development happens in a private repository, of which reviewed snapshots are public (below). "Localhost only" is a property of the deployment, never a reason on its own to dismiss a finding; each limitation below says why it is or is not reachable.

## Assets

| Asset | Where it lives | Sensitivity |
| --- | --- | --- |
| Recordings (audio) | `raw-data/<recording-id>.<ext>`; the originals are moved into `ARCHIVE/` on the recorder | Personal voice notes: high |
| Transcripts | `transcriptions/<recording-id>.md` and `.json`, `transcriptions/_superseded/`; segment text only in these files | High |
| Review notes, rationales, proposed categories, transcript-problem flags | Postgres (`tag_suggestions`, `reviews`, `jobs.last_error`) | High: derived from transcripts and the reviewer's own words |
| Categories and their versions | Postgres | Medium |
| The database | named volume `pgdata`; manual dumps in `backups/*.sql` (git-ignored, plain text, default file mode) | High: holds everything above except the audio |
| `ANTHROPIC_API_KEY` | `.env` (git-ignored), then the environment of every Python container | A paid credential |
| `POSTGRES_PASSWORD` | `.env`, then the environment of `postgres` and every Python container | Protects a database that is also reachable on `127.0.0.1:5432` |
| `raw-data/manifest.csv` | tracked in git: recording ID, sha256, original file name, device path, archive path, recording time | Low to medium: original file names only; never published (`raw-data/manifest.example.csv`, with invented rows, is) |
| Telemetry (`logs/otel/*.jsonl`) | host folder | Must stay free of transcript, prompt and note text (ADR-0016) |
| The recorder | USB mass storage, vfat | Source of untrusted files: the transfer reads whatever is on the volume |

## Actors and trust boundaries

```mermaid
flowchart LR
  subgraph Internet
    ANT[Anthropic API<br/>api.anthropic.com]
    GHR[huggingface.co and its CDN, github.com<br/>pinned STT model and VAD file]
    GHA[GitHub: repo, Actions]
  end
  subgraph Host["Workstation (single user, docker group)"]
    BR[Browser tab<br/>localhost UI]
    OTHER[Other local users,<br/>other browser tabs and pages]
    DEV[(Recorder<br/>vfat, untrusted files)]
    SYSD[systemd user units<br/>.path and .service]
    BLD[Image build<br/>docker build of the worker image]
    DATA[(raw-data, transcriptions,<br/>logs, backups)]
    ENV[(.env: API key,<br/>DB password)]
    subgraph Compose["Compose project voiceintake (published on 127.0.0.1)"]
      UI[ui: Caddy :8080]
      API[api :8000<br/>no auth]
      WRK[worker<br/>STT and tag threads]
      CLI[cli: one-shot]
      PG[(postgres :5432)]
      COL[otel-collector :4318 :13133]
    end
  end
  BR -->|HTTP, Host checked| UI
  OTHER -.->|reaches 127.0.0.1, no auth| API
  UI -->|/api proxy| API
  API --> PG
  WRK --> PG
  CLI --> PG
  API -->|ro| DATA
  WRK -->|raw ro, transcripts rw| DATA
  CLI -->|rw| DATA
  DEV -->|bind mount, rw, rslave| CLI
  SYSD -->|docker compose run| CLI
  ENV -->|env_file| API
  ENV -->|env_file| WRK
  WRK -->|first TAG_N_CHARS of a transcript,<br/>category list, folder name| ANT
  BLD -->|model and VAD, at build time only| GHR
  API -->|OTLP| COL
  WRK -->|OTLP| COL
  COL --> DATA
  GHA -.->|code, logs, artifacts; no recordings| GHA
```

Boundaries, from the inside out:

1. **Recorder to host.** Everything on the volume is untrusted input: file names, sizes, symlinks (skipped by the transfer), and the audio itself, which is later parsed by PyAV (libav) in the worker.
2. **Containers to host data.** Mount flags decide what each service can change (below). The database is the system of record; the paths it stores are never trusted by the API.
3. **Local network surface.** Ports 5432, 8000, 8080, 4318 and 13133 are reachable by every local user and, through the browser, by every web page open on the machine. The API has no authentication; a `Host` allow-list and an `Origin` check on state-changing requests keep web pages out.
4. **Host to Internet.** Only the worker makes outbound calls: Anthropic (every tag job). The running stack makes no other call: the speech model is baked into the worker image and the worker never downloads at run time. Only the image build (`make compose-up`, `make images`, CI) reaches `huggingface.co` and its CDN (the model files) and `github.com` (the Silero VAD file). Nothing else in the stack reaches the Internet.
5. **Repository to GitHub.** CI runs on GitHub-hosted runners; recordings, transcripts and the database never enter the repository except the file names in `manifest.csv`.

## What leaves the machine

**To the Anthropic API** (`worker`, `tag` threads, through LangChain, `src/voiceintake/tagging/prompt.py`):

- the system prompt (`PROMPT_TEMPLATE`) with the per-request category list: key (`C1`...), name, kind and description of every active category;
- the **first `TAG_N_CHARS` characters (default 2000) of the transcript text**, whitespace collapsed (`excerpt`, `render_messages`);
- the source folder name on the recorder (the weak hint, `unknown` when absent);
- on a validation failure, a repair turn: the model's previous answer echoed back and the validation errors with their valid options (`repair_request`, `echo_message`).

Never sent: audio, recording IDs, file names, the full transcript beyond the cut, review notes, previous decisions. `TAG_N_CHARS` is bounded to 1 to 20000 and `Settings` refuses a value outside that range at startup. The request carries `ANTHROPIC_API_KEY`. What Anthropic does with the text afterwards is governed by the account's terms, not by this project. The LangChain instrumentation runs with prompt, transcript and completion content off; the classifier response (rationale, proposed category) is stored in Postgres only.

**To Hugging Face and GitHub, at image build only** (ADR-0022): `deploy/fetch-model.py` (stdlib only, run in the `model` build stage) makes plain HTTPS GETs of the seven recognizer files from `huggingface.co/FluidVoice-Labs/fluid-speech-pro-onnx` at the pinned commit (the CDN serves the bytes) and of the Silero VAD file from the `k2-fsa/sherpa-onnx` release on `github.com`. Each file's size and sha256 is checked against `deploy/model-pins.json` and the build fails on any difference, so a changed file is never baked in silently. No archive is unpacked. Nothing of the user's is sent, and a running worker needs no network for the model.

**To GitHub through CI**: the repository (private) and workflow logs, job summaries and two artifacts: `coverage-py` (`coverage.xml`) and, on a failed `e2e` job, `e2e-diagnostics` (compose logs, the throwaway stack's JSONL logs and Playwright output). Those stacks use the fake LLM, so no transcript leaves for the Anthropic API. The fresh-run stack transcribes three of the user's own recordings, committed to `tests/fixtures/audio/` at the user's request (design rows 76 and 77; the walkthrough's notes are synthetic). Their audio is in the repository history, and the Playwright output of a failed run can show their transcripts. No log, span or metric carries transcript text (ADR-0016). One repository secret exists, `ANTHROPIC_API_KEY`, and one environment secret, `PUBLIC_REPO_DEPLOY_KEY` (next paragraph). `ANTHROPIC_API_KEY` is read by `llm-live.yml` (manual dispatch only, never a required check, enforced by `deploy/ci-consistency.py`), which classifies one synthetic note.

**To the public repository** (ADR-0023): `publish-public.yml` pushes the files of `main` that `deploy/publish/manifest.txt` selects to `immersinn/voice-intake-utils-public`, by hand or, while the variable `PUBLISH_ON_MERGE` is `true`, on each merge. The builder reads the commit, not the working tree, and refuses binary content, symlinks, home paths, unknown email addresses and links to files left out; gitleaks scans the result. The recordings, the real manifest and the working records of the planning (question rounds with their UAT files, retros, reviews, handoffs, the backlog) stay private. No check recognises a sentence taken from a note: that is for the pull request. The write key is `PUBLIC_REPO_DEPLOY_KEY`, a secret of the environment `public-publish` that only runs on `main` can use, valid for the public repository only and used in one step. Actions is off there, and a publish stops when the public repository shows any workflow run.

**Telemetry stays local.** LangSmith tracing and the LangSmith model gateway, which would send prompts to a third party, are forced off for every Python container (the `LANGSMITH_*` and `LANGCHAIN_*` lines in `deploy/compose.yaml`, which win over `.env`). `ANTHROPIC_BASE_URL` and `ANTHROPIC_API_URL` in `.env` stay the operator's setting: they send the prompts, with transcript text, and the Anthropic key to the address they name. Spans, metrics and logs go to `otel-collector` and then to `logs/otel/*.jsonl` (and Jaeger, in memory, with the `tracing` profile). ADR-0016: no transcript, prompt, rationale or note text in spans, logs or metrics. The mechanisms: `process_one_tag` records no exception on its span and never logs `str(exc)` of a model or database error (`worker/tag.py`, `_sanitized`, `_describe`); the database error handler records the exception type only (`api/errors.py`); the LangChain instrumentation has content capture off. IDs, hashes (`input_sha256`), error codes and counts are the only identifiers.

## Network exposure and the API

| Port | Service | Bound | Authentication |
| --- | --- | --- | --- |
| 8080 | `ui` (Caddy; static files, `/api` proxied to `api:8000`) | `127.0.0.1` | none |
| 8000 | `api` (uvicorn) | `127.0.0.1` | none |
| 5432 | `postgres` | `127.0.0.1` | password (`POSTGRES_PASSWORD`) |
| 4318, 13133 | `otel-collector` OTLP/HTTP and `health_check` | `127.0.0.1` | none |
| 16686 | `jaeger` (`tracing` profile) | `127.0.0.1` | none |

Inside the Compose network every service can reach every other; `api` listens on `0.0.0.0` in its container so that Caddy and the published port reach it.

**No authentication, by design.** The API trusts every caller that can reach `127.0.0.1:8000` (or `:8080`). A second local user, or any local process, can read every transcript, note and recording, change categories, record review decisions, discard recordings and queue jobs (each re-tag job is a paid Claude call). That is the accepted cost of a single-user localhost tool; it is why the ports are never published beyond the loopback address.

**Browser-reachable risks and their controls.** A web page open in the user's browser can also reach the loopback address, so the browser is part of the attack surface:

- **Host validation (DNS rebinding).** The API runs Starlette's `TrustedHostMiddleware` with `API_ALLOWED_HOSTS` (default `127.0.0.1,localhost,api`; comma-separated, case-insensitive, port ignored, `*.domain` patterns allowed, at least one entry): any other `Host` gets 400. Caddy (`deploy/Caddyfile`) answers 403 for any `Host` other than `127.0.0.1` or `localhost` (any port). A page that rebinds its own hostname to `127.0.0.1` therefore sends a `Host` neither layer accepts. Keep the two lists in step when a host is added.
- **Origin check on writes.** `RejectForeignOrigin` (`api/origin.py`, wired in `api/app.py`) refuses a `POST`, `PUT`, `PATCH` or `DELETE` whose `Origin` is not the request's own origin (same scheme, host name and port as the `Host` header the browser addressed, which Caddy and the Vite dev proxy pass through; `http://localhost` and `:80` are the same), or whose host name is not in `API_ALLOWED_HOSTS`, or is `null`, malformed or not http(s), with 403 `forbidden_origin`; it logs only the method and path. A request without `Origin` passes (curl, the CLI): only browsers send one, and they always do on a cross-site write. This covers the body-less endpoints (`POST /api/review/retag-flagged`, `.../retag`, `.../undiscard`) that a simple cross-site POST could otherwise reach. Reads rely on the Host validation.
- **CORS is not configured.** There is no CORS middleware, so a cross-origin page cannot read responses (the UI and API share one origin through the Caddy proxy). FastAPI also requires `Content-Type: application/json` for JSON bodies, so a cross-site form cannot post one without a preflight.
- **Framing and content policy.** Caddy sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`, so the UI cannot be framed and loads nothing from another origin.

What remains: a local process or another local user still has full API access (no authentication, by design), and responses served directly by the API on `:8000` do not carry the Caddy headers (the UI at `:8080` does).

## Path handling on the audio and transcript endpoints

No request value ever becomes part of a file path. The endpoints take a UUID (parsed and validated by FastAPI), look the row up, and serve the path stored in the row, after checking it:

- `GET /api/recordings/{id}/audio` (`api/routers/recordings.py`): resolves `recordings.raw_path` (symlinks and `..` included), requires `is_relative_to(RAW_DATA_DIR.resolve())` and a regular file, else 404. Content type comes from the extension (`.mp3`, `.wav`, else `application/octet-stream`).
- `GET /api/transcripts/{id}` and `/markdown` (`api/routers/transcripts.py`) and the review item's excerpt use `transcript_files.inside`, which does the same for `md_path` and `json_path` against `TRANSCRIPTS_DIR`. The tag worker reads the sidecar through the same function.
- Stored paths are written only by the pipeline: `raw-data/<uuidv7>.<ext>` with `ext` taken from the allowed extension list, and `transcriptions/<uuid>.md|json`; original file names from the device are metadata, never path components.
- `api` mounts `raw-data/` and `transcriptions/` read-only, so even a path bug cannot write there.
- The worker applies the same rule before transcribing: it resolves `raw_path` and refuses a path outside `RAW_DATA_DIR` as `io_error` (`worker/transcribe.py`, F13).
- Responses served directly by the API carry no `X-Content-Type-Options: nosniff`; through the UI proxy Caddy adds it. Markdown is served as `text/markdown`, which browsers do not render as HTML; the text comes from speech-to-text.

## Containers

| Service | User | Writable mounts | Notes |
| --- | --- | --- | --- |
| `api` | `vi` (UID/GID of the host user, `HOST_UID`/`HOST_GID`) | `logs/` | `raw-data/` and `transcriptions/` `:ro`; the small `vi-py` image holds no model |
| `worker` | `vi` | `transcriptions/`, `logs/` | `raw-data/` `:ro`; the model is in the `vi-worker` image at `/opt/models/fluid-speech-pro`, root-owned and read-only |
| `cli` (profile `tools`) | `${HOST_UID}:${HOST_GID}` | `raw-data/`, `transcriptions/`, `logs/`, the **device mount root** | see below |
| `migrate` | `vi` | none | one-shot |
| `ui` | `caddy` (non-root, listens on 8080) | Caddy's `/data` and `/config` | static files only |
| `otel-collector` | `${HOST_UID}:${HOST_GID}` | `logs/otel` | config `:ro`; image has no shell |
| `postgres` | the image's `postgres` user | `pgdata` volume | |

Capabilities and hardening: every service sets `cap_drop: [ALL]` and `security_opt: ["no-new-privileges:true"]` (the Python services through the shared `x-py` block). `postgres` adds back `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID` for its entrypoint, which chowns `PGDATA` and drops to the `postgres` user. Root filesystems are writable and there is no `pids_limit`: `read_only` is the stub change `harden-container-runtime` (round 13 Q2). There is no `privileged`, no `network_mode: host` and no Docker socket mount. The Python image installs `libgomp1`, runs `apt-get upgrade`, removes pip, copies only the venv, `LICENSE` and `NOTICE` (never `.env` or data: the `COPY` lines are explicit, and `.dockerignore` excludes the data folders and every `.env` file). `ANTHROPIC_API_KEY` reaches `api` and `migrate` as well as the worker through the shared `env_file`, although only the worker and `vi tag` need it (accepted, round 13 Q1: the API already holds the database password, so moving the key out gains little; revisit with `add-db-backup`, the next change to `deploy/compose.yaml`, or the stub change `isolate-tagging-agent`).

The user running the stack is in the `docker` group, which is root-equivalent on the host; the systemd unit and every `make compose-*` target run with that privilege.

## The device bind mount

`cli` bind-mounts `DEVICE_MOUNT_ROOT` (default `/run/media/immersinn`) at the same path, read-write, with `rslave` propagation, so a recorder mounted after the container started is visible. Consequences:

- The container can read and write **every removable volume of the user** mounted under that root, not only the recorder. Write access is needed for the archive step (moving transferred files into `ARCHIVE/`, never deleting). Only `vi transfer` touches it; the code touches `REC_FILE/` and `ARCHIVE/` of the volume named by `--device`.
- The host trigger (`deploy/host/voiceintake-transfer.*`) fires on the mount directory `DEVICE_MOUNT_ROOT/DEVICE_LABEL`, then runs `vi transfer` without interaction. Any USB volume with that label and a `REC_FILE/` folder is treated as the recorder (device identity is the label plus `REC_FILE/`, ADR-0012).
- `transfer/device.discover` walks `REC_FILE/` with `os.walk` (directory symlinks are not followed), picks files by extension and **skips symlinks and non-regular files** with a WARNING naming the file (F3), so a volume prepared with symlinks cannot make the transfer copy host- or container-readable files into `raw-data/`. `open_device` refuses a `REC_FILE` that is itself a symlink, which `os.walk` would otherwise walk.
- The audio from the volume is parsed by PyAV in the worker, which holds the database password and the API key in its environment. A crafted file is the main untrusted-input path of the system.
- A hostile volume can fill `raw-data/` (no size limit) and its file names end up in the database, the manifest and the UI (React escapes them). `manifest.csv` writes names exactly as stored, so a name that starts with `=`, `+`, `-` or `@` would run as a formula if the file were opened in a spreadsheet program. Accepted (F14, round 13 Q5): the manifest is the off-database copy of the ID-to-name map, read back as data and never opened as a spreadsheet, and escaping would change names that start with `-` or `+`. The recorder names its files `YYMMDD_HHMM`.
- `install-host.sh` rejects `| & \ % $ " '` in the mount and project paths and takes only numeric poll values, so the values it writes into the unit files cannot break out of them.

## API key and secrets

- `ANTHROPIC_API_KEY` and `POSTGRES_PASSWORD` live in `.env` (git-ignored; `.env.example` has them empty), mode as created by the user. Compose passes `.env` to the Python services through `env_file`, so the values are in the container environment (`docker inspect`, `/proc/<pid>/environ` of the container user).
- In code both are `pydantic.SecretStr` (`config.py`), unwrapped in exactly two places: `Settings.database_url` and the `api_key` option of the chat model (`worker/tag.py`). `GET /api/config` and `vi config` return `Settings.public_dict()`, which drops both keys. `public_dict`, `repr` and `str` of `Settings` redact the userinfo password of `DATABASE_URL` and the value of any query parameter whose name contains `password`, `passwd`, `secret`, `token` or `key` (`config.py`, `_redact_url`; F9); an unparseable URL renders as `<unparseable>`. `GET /api/health` reports only the boolean `llm_key_configured`.
- Error paths avoid echoing secrets: the worker logs only the exception type and HTTP status for provider errors, the health probe logs only the exception type (a driver message can carry the connection string), and `jobs.last_error` holds a code and a message that names no key. (For `invalid_output` it holds the validation log, which can quote the transcript: it is database content, never telemetry.)
- The Compose file requires `POSTGRES_PASSWORD` (`:?`). Throwaway stacks generate a random one and write their own `.env` with mode 600 under `.throwaway/` (git-ignored); they never read the repository's `.env`.
- gitleaks scans the full history on every pull request and the working tree in `make check`. Its config allowlists `.env`, `.env.*` (the git-ignored home of secrets), `.env.example`, `node_modules`, `.venv`, `ui/dist`, `coverage`, `htmlcov` and `model-cache` by path; because that path rule also applies to the history scan, a `.env` committed with `git add -f` would not be reported by gitleaks. `deploy/ci-consistency.py` (`make workflows`, CI) therefore fails when git tracks a `.env` or `.env.*` other than `.env.example`, or when any commit reachable from HEAD added one (a file committed and deleted again; the CI job checks out the full history); the allowlist itself is unchanged (partly fixed, F4).
- The CI secrets are `ANTHROPIC_API_KEY`, available to `llm-live.yml` only, and `PUBLIC_REPO_DEPLOY_KEY`, available to `publish-public.yml` only. Workflows use `permissions: contents: read`; the weekly scan's notify job adds `issues: write`. Triggers are `push` (`main`), `pull_request` (opened, synchronize, reopened, ready for review; drafts skip every job), `schedule` and `workflow_dispatch`; there is no `pull_request_target`. Which jobs run on which event: `docs/architecture/physical.md`, "CI and quality gates".

## Fakes guard

`STT_ENGINE=fake` and `LLM_PROVIDER=fake` are refused by `Settings` unless `VI_ALLOW_FAKES=true` (a model validator, so every service that loads settings fails to start; ADR-0017). Both lines must be present in `.env` or the environment of a stack; the repository's committed `.env.example` has them commented out, `compose.yaml` sets neither, and the throwaway script sets them only through `--env` for projects named other than `voiceintake`. A real stack therefore cannot fall into the fakes through a typo in one variable. Residual: with both lines set deliberately the stack runs on canned answers and `/api/health` reports the model and key as present, so nothing in the UI shows it; the worker logs a WARNING and stored transcripts and suggestions carry engine/provider `fake`.

## Supply chain and scanning

- Python dependencies are locked (`uv.lock`, `uv sync --frozen`), UI dependencies locked (`package-lock.json`, `npm ci`). Renovate proposes grouped weekly updates; patches and dev-only minors auto-merge once CI is green.
- Images: `python:3.14-slim-trixie`, `node:26-alpine`, `caddy:2-alpine`, `postgres:18`, the collector (`0.165.0`) and Jaeger (`2.23.0`) are pinned by tag, not digest (round 13 Q4: digest pins wait for Renovate, `openspec/backlog.md`). The uv image is pinned to `0.13.8` in `deploy/py.Dockerfile` and the dev container.
- GitHub Actions are pinned by major tag (`actions/checkout@v7`, `aquasecurity/trivy-action@v0.36.0`, ...), not by commit SHA; the Semgrep job runs the `semgrep/semgrep:1.185.0` image. gitleaks, Trivy and actionlint binaries are pinned by version, and gitleaks is checksum-verified (`deploy/ci-consistency.py` keeps all of these versions, uv and Semgrep included, in step).
- Scans: gitleaks (history and tree), ruff `S` rules, Semgrep (`p/python`, `p/typescript`, `p/react`, `p/owasp-top-ten`, `ERROR` blocks), `trivy fs` (lock files, Dockerfiles, Compose; strict) and `trivy image` of every image (`--ignore-unfixed`; weekly report of what that hides), the dependency licence check (`make license-check`, `docs/licensing.md`). The STT model download is sha256-pinned.
- Scripts that delete: `deploy/walkthrough.sh` validates its project name (`[a-z0-9][a-z0-9_-]*`) and removes its work folder only when it is under `.throwaway/` (F12), as `throwaway-stack.sh` does. The walkthrough's and the fresh run's Playwright configs (`ui/e2e/throwaway-guard.ts`) refuse a live project name and a base URL on the live UI's default ports (8080 or none), and they run only when the URL's port is one that the named throwaway project's `ui` container publishes (`docker ps` on the Compose labels), so a live UI moved to another port with `VI_PORT_UI` is refused too.
- Accepted findings, their reasons and their expiry dates (at most 30 days) are indexed in `security/README.md`; each lives in the tool's own ignore mechanism.

## Review findings (M4)

The M4 review (task 10.4) read the whole codebase: no critical or high findings. Open questions are in `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/questions/round-13-security-review.md` (Q1 to Q6); the defaults apply until they are answered.

| Id | Severity | Status | Where |
| --- | --- | --- | --- |
| F1 Host and Origin not validated (DNS rebinding, cross-site writes) | medium | fixed | `api/origin.py`, `api/app.py`, `API_ALLOWED_HOSTS`, `deploy/Caddyfile` |
| F2 Anthropic key in the environment of `api` and `migrate` | low | accepted (round 13 Q1; `isolate-tagging-agent` would resolve it) | shared `env_file` in `deploy/compose.yaml` |
| F3 File symlinks followed by transfer discovery (and a symlinked `REC_FILE`, Copilot on PR 9) | low | fixed | `transfer/device.py` |
| F4 gitleaks allowlists `.env` paths in the history scan | low | partly fixed (allowlist unchanged: `.gitleaks.toml` is not agent-editable) | `deploy/ci-consistency.py`, `.dockerignore` |
| F5 Sidecar parse failure logged transcript text | low | fixed | `api/routers/transcripts.py` |
| F6 Default capabilities, no `no-new-privileges` | low | partly fixed (`read_only`: stub change `harden-container-runtime`, round 13 Q2) | `deploy/compose.yaml` |
| F7 `cli` sees every removable drive | low | accepted (round 13 Q3) | `deploy/compose.yaml` |
| F8 No framing or content-security headers | low | fixed | `deploy/Caddyfile` |
| F9 `DATABASE_URL` query password visible in repr and config | low | fixed | `config.py` |
| F10 `TAG_*` and `LLM_TRANSPORT_RETRIES` unbounded | low | fixed | `config.py` |
| F11 Unpinned uv and Semgrep images; tag-only pins | low | partly fixed (digest pins wait for Renovate, round 13 Q4) | `deploy/py.Dockerfile`, `.github/workflows/security.yml`, `deploy/ci-consistency.py` |
| F12 `walkthrough.sh` deleted an unvalidated path | low | fixed | `deploy/walkthrough.sh` |
| F13 Worker read `raw_path` without containment | low | fixed | `worker/transcribe.py` |
| F14 Formula cells in `manifest.csv`; `.env` in build context; fakes not visible | low | partly fixed: `.env` excluded; formula cells accepted (round 13 Q5); fakes banner in the backlog (round 13 Q6) | `.dockerignore`, `transfer/manifest.py` |

## Accepted findings

See `security/README.md` (active entries) and `.trivyignore.yaml`. At the M4 review the two Caddy CVE entries (`CVE-2026-78661`, `CVE-2026-97054`) were re-checked: Caddy `v2.11.9` is still the latest release and the `caddy:2-alpine` image is that version, so no fix is available and they stay until 2026-12-13.

## Known limitations and residual risks

1. **No authentication.** Another local user or process has full access to the API; web pages are kept out by the Host allow-list and the Origin check, not by a credential.
2. **Plain-text data at rest.** Recordings, transcripts and `backups/*.sql` are ordinary files owned by the user; the database volume is unencrypted. Disk encryption is the user's job.
3. **The API key is in the environment of containers that do not use it** (`api`, `migrate`, `cli`) and visible to anyone with Docker access (F2, accepted in round 13 Q1).
4. **Untrusted media on the auto-transfer path.** Anything on a volume labelled like the recorder is copied (regular files only) and later decoded without sandboxing beyond the worker container's settings.
5. **Container root filesystems are writable** (F6; stub change `harden-container-runtime`, round 13 Q2); capabilities are dropped and privilege gain is off.
6. **The cli container sees all of the user's removable media** (F7, accepted in round 13 Q3).
7. **Telemetry text rule is enforced by code review and tests, not by a scrubbing processor.**
8. **Supply chain pins are tags and major versions** for the base images and Actions, not digests and SHAs (F11; digest pins wait for Renovate, round 13 Q4); gitleaks cannot report a force-added `.env` (F4), so the tracked-file and history check stands in.
9. **A stack on fakes is not visible in the UI** (round 13 Q6, backlog); only a worker WARNING and the stored engine/provider show it.
10. **Anthropic retains what it receives** per the account's terms; reduce exposure with a smaller `TAG_N_CHARS`.

Changes that touch the API, the CLI, file handling, the device mount, secrets or dependencies go through the `security-review` skill before a pull request (AGENTS.md).
