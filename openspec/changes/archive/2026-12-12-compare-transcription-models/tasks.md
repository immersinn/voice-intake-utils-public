Tasks are grouped into milestones, and each milestone has its own phase branch (design D14). Phase N is milestone N.

- **Gates:** a milestone ends with a **gate**. For a milestone that changes code, the gate is the PR from
  `phase/compare-transcription-models/<N>` into the spec branch, with `make pre-pr` green. Every gate ends with the user confirming
  the result before the next milestone starts. Gate order is in the `phase-lifecycle` skill; each gate task below lists its files
  in one sub-list. Automated checks come first: every check a test can do is a test, so the UAT file holds judgement calls only.
- **References:** design references are to this change's `design.md`.
- **Decisions:** rounds 1 and 2 are answered and folded in (design "Resolved decisions"). Round 3 was never answered and is
  replaced by round 4 (`questions/round-4-design-decisions.md`), answered on 2026-11-23 and folded in.
- **Timing:** the initial change `add-voiceintake-initial-scope` is complete, archived and on `main` (2026-11-22), so work can start
  once the Milestone 0 start gate (0.4) passes (round-2 Q2, design D14).
- **Pipeline data:** reading pipeline data (`raw-data/`, `transcriptions/`) by hand is done only on the user's request (AGENTS.md).
  Otherwise the project's own commands read it. Tests, smoke tests and the `sample`, `tag` and `signals` tests run on fixtures and
  throwaway stacks with the fake engine and the fake chat model; only the operational steps read the live data, read-only, on the
  user's request.
- **Test levels:** each behaviour task names its test level: unit, integration (with the test database), live suite, or throwaway
  stack. Judgement calls only a person can make are listed under "UAT judgement calls" at the end of this file.

### Process

- **Worktree and branches:** each phase works in `../VoiceIntake-compare-phase-<N>`, cut from
  `origin/spec/compare-transcription-models`
  (`git fetch && git worktree add ../VoiceIntake-compare-phase-<N> -b phase/compare-transcription-models/<N> origin/spec/compare-transcription-models`,
  then `uv sync --locked && (cd ui && npm ci)`). Process and tooling work goes on `chore/compare-transcription-models/<topic>`.
- **PRs:** push and open a draft PR after the phase's first commit. Every report names the branch, the push, the PR and CI state.
  Phase and chore PRs go into the spec branch by rebase (linear history). The spec branch goes into `main` by squash, one PR, when
  every task is done and the change is archived.
- **CI and reviews:** check CI on the PR head at hand-off points (a task group done, before a Copilot request, before saying
  "green", before UAT). Copilot rounds run when the code is done and CI is green. Merge only when the user says so.
- **Commits and fan-out:** `deploy/commit-paths.sh MSGFILE PATH...`. Independent tasks fan out to sub-agents with the preamble in
  `.claude/skills/openspec-apply-change/brief.md`; the orchestrating session integrates, runs the gate and commits.
- **Docs and reviews per phase:** run the `architecture-docs-sync` materiality check before reporting a phase complete and put a
  `Docs:` line in the summary. `security-review` runs in the phases that add dependencies, downloads or API calls (M2, M5) as well
  as at close-out.
- **Design choices:** a choice that changes behaviour, an interface, a dependency, configuration or a model parameter goes to the
  user before it is built on, and its answer becomes a design row marked "(user, <date>)".

## Milestone 0: plan on the remote, then wait

### 0. Plan and start gate

- [x] 0.1 Put the plan on the remote (design D14): `spec/compare-transcription-models` was created from `main` with this folder
      committed, and pushed on 2026-11-19 at the user's direction. The untracked copy in the main checkout was removed.
- [x] 0.2 Wait for `add-voiceintake-initial-scope` to be complete, archived and merged into `main`. Done 2026-11-22: the initial
      change is on `main`, and `spec/compare-transcription-models` was rebased onto `main` that day. No sync PR is needed (linear
      history).
- [x] 0.3 Re-check the plan against the merged code and data model, and fold any differences in with `/opsx:update`, plus a
      decision round if they need the user. The re-check of the merged code was done on 2026-11-22 (this fold, task 0.5): round 11
      of the initial change, the `cli` service and its mounts, the classifier entry point and the stored classifier snapshot, how
      the production excerpt is built, the Context state. The leaderboard re-check was done on 2026-11-23: Fluid
      Speech Pro was added as a sixth model at the user's choice (design row 25); Rumble-2-Flash is weaker than Qwen3-ASR-1.7B.
- [x] 0.4 Start gate: the user confirmed the re-checked plan on 2026-11-23 (round 4, the weekly scan and the sixth model
      settled). Separately, and at the user's call (not done yet), the user runs `deploy/github/protect-main.sh` for `spec/compare-transcription-models`.
- [x] 0.5 Fold the merged initial change into the plan: the PR from `chore/compare-transcription-models/fold-main` into the spec
      branch (rebase merge, PR #16, merged 2026-11-23). No code changes, so `make pre-pr` was not needed.
- [x] 0.6 Fold round 4, the weekly scan and the sixth model, and bring in `main`'s #15 (the CI RTF bound): PR #17 from
      `chore/compare-transcription-models/round-4-fold` into the spec branch (rebase merge), with `HANDOFF.md` for Milestones 0
      and 1. Done when it is merged. Merged 2026-11-23; the chore branch is deleted, local and remote.

## Milestone 1: feasibility spike

### 1. Spike

- [x] 1.1 In a new worktree, cut `phase/compare-transcription-models/1` from the spec branch (design D14). Done 2026-11-23:
      `../VoiceIntake-compare-phase-1`.
- [x] 1.2 Confirm the baseline segment layout from the code, without reading transcripts:
  - Check whether `voiceintake.stt.parakeet` and `writers` produce exactly one JSON segment per VAD chunk of at most
    `STT_CHUNK_MAX_S`.
  - Confirm it with a unit-level test (unit) running `write_transcript` on the result of a `ParakeetEngine` with scripted VAD and
    recognizer seams (the `STT_ENGINE=fake` engine skips chunking, so it cannot show the layout).
  - If segments are not one per chunk, switch D3 to the rerun-VAD fallback and record that in the design.
  - Count, from the code path and that scripted run, how chunks with empty text are dropped (D3 blind spot). On the real data,
    the count comes from the run manifest, not from reading transcripts.
  - Done 2026-11-23: one segment per non-empty chunk, each spanning its chunk; an empty or whitespace chunk is recognised and then
    dropped with no placeholder (`tests/stt/test_segment_layout.py`). D3 stands. The transcripts cannot give the dropped count
    on real data, so `run` re-runs the VAD for it (design row 26, task 3.6).
- [x] 1.3 Throwaway spike in the scratch area, not committed as product code. Do it on Python 3.14:
  - Check each default candidate's HF repo id, licence and gating (design D2). For the fp32 Parakeet repo
    `csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3`, also verify the recorded revision `5fcc0122fe87`.
  - Install faster-whisper, transformers and CPU torch.
  - Load each candidate and transcribe the committed fixture `tests/fixtures/audio/01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3`, cut at
    the same chunk boundaries the production VAD gives it.
  - For fp32 Parakeet, compare its fixture output with the int8 production engine's output on the same chunks.
  - For Fluid Speech Pro, find FluidVoice's sherpa-onnx (ONNX) build of `FluidVoice-Labs/fluid-speech-pro`, check that it includes
    the extra encoder block and loads in sherpa-onnx's offline transducer recognizer with the `ParakeetEngine` settings, and pin
    its repo id and revision. Do not use the Transformers weights (they omit the block). If FluidVoice has not published an ONNX
    build, skip the model: no third-party or self-made export and no NeMo build (design row 27).
  - Do not run on any other real recording unless the user asks.
  - Record whether it loads, peak RSS, RTF and the output shape (words, timestamps, `avg_logprob`).
  - Pin each model's HF commit revision.
  - Replace a candidate that cannot run on 3.14 from the D2 fallback list.
  - Done 2026-11-23 in `~/.cache/voiceintake-compare-spike/` (outside the repo; its downloads are kept for Phase 2, design D4).
    All five candidates load and run on 3.14.4, and none is replaced. FluidVoice publishes its own ONNX build, which includes the
    extra block. Results and revisions are in design D2, and packaging findings in D4.
- [x] 1.4 Write the spike results into design D2 and D4: revisions, RTF, RAM, on-disk weight sizes and any fallback model. Ask the
      user for the total audio duration, or read `duration_s` from the transcript front matter with their permission, and estimate
      the full run time.
  - Done 2026-11-23. The total duration came from the read-only API (`GET /api/recordings`, aggregates only, at the user's go-ahead):
    24 recordings, 3,716 s. The estimate is about 6 to 8 hours for the default sample (design D4). Open decisions for the gate are
    in design "Open Questions".
- [x] 1.5 Gate M1: the user confirms the model set and the run-time estimate. A replaced candidate needs the user's approval.
  - Gate record `phase-1-uat-plan.md`; UAT file `questions/uat-m1.md`. Its judgement calls are the model set, the estimate, and
    the three choices the spike turned up: the torch and torchaudio pairing, Fluid's files, and the LLM token cap (design "Open
    Questions").
  - The phase carries planning artefacts (design D2 to D5, Risks, Open Questions, the proposal, these tasks) and one unit test
    (task 1.2, merged in PR 20), but no image, so `make pre-pr` is not needed; `make check` and CI are green on the head.
  - After the answers are folded in (design rows, the specs where a decision needs one): `HANDOFF.md` for Milestone 2 on the
    phase branch; reconcile `tasks.md`, record, UAT file, handoff and PR body.
  - Done 2026-11-23. The user took the default for all five items (design rows 28 to 32): the five candidates and the 6 to 8 hour
    estimate, torch 2.11.0 with torchaudio 2.11.1 pinned exactly, Fluid's fp32 files in normal mode, and the 256-token cap. Item
    2's answer asks that an interrupted run resume per recording file without redoing finished work (row 29); the spec
    "Candidate transcription run" now says how, and row 33 records the build choices.

## Milestone 2: scaffold and candidate transcription

### 2. Scaffold

- [x] 2.1 Add the `comparisons/` data directory:
  - a committed `.gitkeep` and an ignore rule for everything else;
  - an entry in `.dockerignore`;
  - an entry in the AGENTS.md "Repository conventions" list.

  Check that the local gitleaks directory scan and `trivy fs` skip it or treat it safely (check by hand: `make check`).
  - Done 2026-11-23: both scanners walk it as they walk `transcriptions/` (no allowlist entry), which is safe: gitleaks then
    also catches a secret in comparison output, and `trivy fs` finds no lock or IaC files there. `make secrets` and `make trivy-fs` pass with a file in it.
- [x] 2.2 Add the `compare` optional extra to `pyproject.toml`: faster-whisper, transformers, accelerate, torch from the PyTorch
      CPU index through `[tool.uv.sources]`, rapidfuzz and huggingface-hub. Mark the torch index `explicit` and scope it to the
      `compare` extra. Update `uv.lock` and check that `vi-py` still syncs without the extra. Add the new dependencies' licences to
      `security/licenses.toml` and run `make license-check` (integration: the check passes). Every new hand-written file gets an
      SPDX header (`make check` runs the spdx check).
  - torchaudio joins the extra, because Granite needs it (spike, design D4).
  - Pin exactly (`==`, design D4, rows 30 and 33): torch 2.11.0, torchaudio 2.11.1, transformers 5.24.0, accelerate 1.16.0,
    faster-whisper 1.2.1, ctranslate2 4.9.1 and tokenizers 0.23.3. rapidfuzz and huggingface-hub keep `>=` bounds. Test level:
    unit, a test that reads `pyproject.toml` and checks each pin (spec "Transcript libraries pinned exactly").
  - Done 2026-11-23: the extra resolves with no production pin moved (sherpa-onnx 2.0.1; onnxruntime 1.32.0 joins the lock
    through faster-whisper). `regex` is accepted by a scoped licence exception (design row 35). Test `tests/compare/test_extra_pins.py`.
- [x] 2.3 Write `deploy/compare.Dockerfile` (D4): tag `vi-compare:ci`, non-root `HOST_UID`, `uv sync --extra compare`, and
      `HF_HOME=/app/compare-model-cache`.
  - Add it to `make images`, `make trivy-image` and `make license-check-image`, which today hardcode `vi-py:ci vi-ui:ci`.
  - Build and scan it once up front, on the PR that adds it, and after that only when compare code or its Dockerfile changes
    (round-4 Q2 (b)): a step-level path filter inside the existing `docker-build` (`ci.yml`) and `trivy-image` (`security.yml`)
    jobs, so the required check names in `deploy/github/protect-main.sh` do not change. `make pre-pr` builds and scans it at this
    change's gates.
  - The weekly scheduled and manually dispatched `security.yml` run builds and scans it whatever changed (design row 24), with the
    same blocking and informational steps as `vi-py` and `vi-ui`. Test: a `workflow_dispatch` run on the throwaway branch (3.8).
  - Accepted findings go in `.trivyignore.yaml` with a reason and an expiry of at most 30 days, indexed in `security/README.md`.
  - Run `make workflows` and the `ci-review` skill. Test level: throwaway branch, one full CI run (see 3.8).
  - Done 2026-11-23: `vi-compare:ci` builds (2.42 GB), `make trivy-image` and `make license-check-image` are clean. The CI
    steps run when `src/voiceintake/compare/` or the Dockerfile changes, always on schedule and dispatch; their first full CI run
    is task 3.8.
- [x] 2.4 Add the `compare` service to `deploy/compose.yaml` under the `compare` profile:
  - its own environment (not the `py-env` anchor) with `HF_HUB_OFFLINE=1`, `COMPARE_THREADS` and the install's
    `STT_CHUNK_MAX_S` (for the VAD re-run, design D3);
  - read-only `raw-data/` and `transcriptions/`, and read-write `comparisons/`;
  - the `compare-model-cache` volume;
  - `cap_drop: [ALL]` and `no-new-privileges` like the other services, with its writable caches in named locations (`/tmp`,
    `HF_HOME` on the cache volume, `TORCH_HOME`, `XDG_CACHE_HOME` and `HOME` on tmpfs or the cache volume), ready for
    `harden-container-runtime`;
  - every host path through a `VI_*` variable (ADR-0018), including a new `VI_IMAGE_COMPARE` and a cache variable, so throwaway
    stacks work (`deploy/throwaway-stack.sh`);
  - `compare` added to the profile list in the header comment of `deploy/compose.yaml`.

  Add a read-write `comparisons/` mount to the `cli` service (D4). Add `make compare ARGS=…`, `make compare-cli ARGS=…` and the
  host-side `make compare-publish RUN=…` (D11, D12). Add `COMPARE_THREADS` to `config.py`, `.env.example` and the shared
  definitions in `docs/interfaces.md`. The `compare` service gets no `env_file` and no secrets, and `make compare` clears
  `HF_HUB_OFFLINE` only for `fetch-models` (D4). `make compare-publish` takes `DEST` (D11).
  Update the "Configuration keys" table in `docs/interfaces.md` with `COMPARE_THREADS` (a setting; the glossary, candidate limit,
  class names and similar fixed lists are constants in code).
  - Done 2026-11-23: variable names and writable locations in design row 36.
- [x] 2.5 Add runtime checks (integration against `make compose-config`, and one throwaway stack for the image-level check):
  - The production image lacks torch, transformers and faster-whisper (spec "Production image unchanged"), as an image-level check
    in `make images`.
  - `docker compose config` without the profile has no `compare` service.
  - The `compare` mounts of `raw-data/` and `transcriptions/` are read-only.
  - `git check-ignore` covers a file in `comparisons/`.
  - The `compare` service has no `env_file`, no secrets, `cap_drop: [ALL]` and `no-new-privileges`.
  - Done 2026-11-23: `tests/test_compose_compare.py` (rendered config, skipped without Docker) and the `find_spec` check in
    `make images`.

### 3. Registry, inputs and engines

- [x] 3.1 `compare/registry.py`: model entries with their family, pinned with the revisions from task 1.3, the default set,
      validation of `--models` (unknown key, more than 5 candidates), and `vi compare models`. The baseline entry is the pair
      (`model_name`, `model_version`), where `model_version` is the sha256 pin of the production archive (`MODEL_PINS` in
      `model_cache.py`). Test level: unit.
  - Done 2026-11-23: `compare/registry.py`, `tests/compare/test_registry.py`; `vi compare models` in `compare/commands.py`.
- [x] 3.2 `vi compare fetch-models`: download pinned snapshots with huggingface-hub, verify the revision, and report what is cached.
      `run` refuses snapshots that are missing or mismatched with `model_not_cached`. Fp32 Parakeet needs its own download path
      (the HF repo; `ensure_model` and `Pins` cannot be reused). It also fetches the pinned Silero VAD from `MODEL_PINS` into the
      compare cache for the VAD re-run (design D3, row 26), through a VAD-only fetch added to `model_cache` that uses the same
      sha256-checked download as `ensure_model` without the int8 archive (production behaviour unchanged). Test level: unit with
      a mocked hub and downloader.
  - From the spike (design D4): fp32 Parakeet and Fluid are downloaded with `local_dir` as real files, because onnxruntime refuses
    external weights reached through the hub cache's symlinks. Every snapshot is downloaded in full, with no file patterns
    (Granite's `chat_template.jinja`).
  - Seed the cache volume from the spike's kept downloads (`~/.cache/voiceintake-compare-spike/hf`) where the revisions match,
    so they are not downloaded again (user, 2026-11-23).
  - Done 2026-11-23 (code): `compare/fetch.py`, `model_cache.ensure_vad`, `--seed-from` and `make compare-seed` (design rows 34,
    37); unit tests with a fake hub. Seeding the real cache from the spike's downloads runs before the smoke run (3.7).
- [x] 3.3 `vi compare sample` in the `cli` service (spec "Recording population", design D3):
  - Find the qualifying recordings: a `done` transcript from the baseline (`model_name`, `model_version`) group, ignoring
    `_superseded/`, plus the `raw-data/<id>.*` audio. Count the recordings from other production models. Exclude fake-engine
    rows (`engine` or `model_name` = `fake`).
  - Order reviewed, non-discarded recordings first (a review is found through `recordings.assigned_review_id`), then the rest with discarded last, each group seeded from the run id.
  - Apply `--limit` and `--recording`.
  - Read the review state in a read-only transaction and compute each audio sha256.
  - Write `sample.json` (text-free).
  - Read `original_name` from the `.md` front matter for the review headings.
  - Tests (integration, test database, fixtures and the fake engine): reproducibility, fakes excluded, and that no table changes.
  - Done 2026-11-23: `compare/sample.py`, `tests/compare/test_sample.py` (test database).
- [x] 3.4 Cut list and audio slicing (D3): decode once with `voiceintake.stt.audio.decode_audio`, slice by baseline segment bounds, and
      fail a cut longer than the model's window with `cut_too_long`. Test level: unit on synthetic audio.
  - Done 2026-11-23: `compare/cuts.py`, `tests/compare/test_cuts.py`.
- [x] 3.5 `CutEngine` protocol, `CutResult`, `FakeCutEngine`, and adapters with the D5 decoding settings and `COMPARE_THREADS`.
      Test level: unit, each adapter with its library mocked.
  - Parakeet fp32 and Fluid Speech Pro (sherpa-onnx): reuse the production recognizer settings and token grouping from `voiceintake.stt.parakeet`
    without changing that module's behaviour.
  - Whisper (faster-whisper).
  - Qwen3-ASR and Granite (transformers): strip Qwen's `language … <asr_text>` prefix; stop at 256 new tokens per cut (a
    constant) and flag a cut that reaches the cap as truncated, keeping its text (design D5, row 32). Cases: a cut at the cap is
    flagged; a cut that ends earlier is not.
  - Done 2026-11-23: `compare/engines/`, `tests/compare/test_engines.py`; `tests/compare/test_engines_real.py` (marked `slow`,
    runs only with `VI_COMPARE_MODELS_DIR`) is the first check against the real libraries.
- [x] 3.6 `vi compare run RUN`, reading `sample.json`:
  - Run manifest (UUIDv7 run id, git commit, registry entries, baseline provenance, per-pair status, timing and peak RSS).
  - VAD re-run per recording (D3, design row 26): `SherpaVad` and then `limit_chunks`, with the pinned Silero model and the
    install's `STT_CHUNK_MAX_S`. A post-limit chunk matches a baseline segment when its start and end are within one VAD window
    (512 samples) of the segment's. The manifest records, per recording, the VAD chunks with no baseline segment and the baseline
    segments with no VAD chunk, plus the `STT_CHUNK_MAX_S` value and sherpa-onnx version used. The cut list stays the baseline
    segments. A missing Silero file refuses the run up front with `model_not_cached`. A VAD failure on one recording records
    null counts and the exception type, and the candidates still run.
  - Test level for the VAD re-run: unit with a fake VAD. Cases: one dropped chunk counted; one unmatched segment counted while the
    recording still runs; a chunk over the limit split into two pieces that match two segments with nothing counted; the Silero
    file missing; a VAD error giving null counts.
  - Copy the baseline into `hyp/`.
  - Process one model at a time.
  - Per-pair failure handling and exit codes from D12.
  - Resume per `(model, recording)` pair (design D6, rows 29 and 33): temporary file and rename for each output and each manifest
    update, the pair marked `done` right after its file is in place, `--resume` with the `run_params_changed` check (revision,
    decoding parameters, library versions), and `run_already_started` without `--resume`. The truncated cuts per pair go into
    the manifest.
  - Test level: unit with `FakeCutEngine`, including a text-free manifest test. Resume cases: a run killed in the middle of a pair
    (the fake raises on the 8th recording) leaves 7 output files and no partial file, and `--resume` runs only the rest; a `done`
    pair with a missing or broken file runs again; a `failed` pair runs again; `run` without `--resume` on a started run exits 2
    with nothing changed; a changed library version gives `run_params_changed`; a leftover temporary file is deleted.
  - Done 2026-11-23: `compare/run.py`, `manifest.py`, `vad_check.py` and their tests (FakeCutEngine, scripted VAD, synthetic
    audio); a changed `STT_CHUNK_MAX_S` also refuses a resume (design row 37).
- [x] 3.7 `make compare-smoke` (throwaway stack): runs as its own Compose project with its own data root, so it never touches the
      live stack, and runs one real model on the committed fixtures (three recordings in `tests/fixtures/audio/`), with a line
      added to `tests/fixtures/README.md`. The fixtures have personal content: assert lengths, counts and timestamps only, never
      words, in tests, logs or messages, and write outputs outside `tests/fixtures/`. It is manual and not part of `make check`.
  - Done 2026-11-23: `deploy/compare-smoke.sh` (project `voiceintake-csmoke`, ports +14000). With warm caches it passed in
    248 s: 3 recordings, 3/3 pairs done, 22 segments with identical bounds, VAD counts for all 3, no segment text in `run.json`.
    Also: `tests/compare/test_engines_real.py` ran all five adapters on the seeded cache (5 passed, 3.5 min).
- [x] 3.8 Gate M2 (code): push the scaffold to a throwaway branch for one full CI run (new image and CI jobs, AGENTS.md). Then run
      `make pre-pr`, `code-review`, `ci-review` and `security-review` (new dependencies, model downloads), and the
      `architecture-docs-sync` check, and open the phase PR (the draft PR already exists from the first commit; mark it ready only
      after the gate steps in 3.10).
  - Done 2026-11-23: full CI on PR 24 built the compare image (`docker-build`, `build=true`), and a `workflow_dispatch` run
    of `security.yml` on the phase branch built and scanned it (run 45292762049, green); the PR's own CI stands in for a
    separate throwaway branch. `make pre-pr` green (1151 tests, 99 %); `code-review` (4 important, 3 nits, all fixed,
    design rows 38 and 39), `ci-review` (compare.Dockerfile pins added to ci-consistency), `security-review` (no findings at
    confidence 8 or more), docs synced (physical, logical, interfaces, runbook).
- [x] 3.9 Operational step, run by the user or on the user's request: `make compare ARGS="fetch-models"`, then
      `make compare-cli ARGS="sample"` and `make compare ARGS="run RUN"` on the real recordings. Record the run id and RTF.
  - Done 2026-11-23 at the user's request: run `01a20aec-40bc-7516-a185-2815ba87a6ae`, 20 reviewed recordings (3,676 s),
    17:20 to 23:00 MST, from the phase worktree with the live data mounted read-only (cli image `vi-py:compare-m2`, so
    the live `vi-py` tag and services were untouched) and the verified host cache `~/.cache/voiceintake-compare-models`.
    All 100 pairs `done`, none failed; 664 segments per model with the baseline's bounds. Mean RTF: fp32 Parakeet 0.26,
    Whisper 3.19, Qwen3-ASR 0.79, Granite 0.94, Fluid 0.25. One Granite cut reached the token cap. VAD re-run: 34 chunks
    the baseline dropped as empty, 0 unmatched segments. Peak RSS about 16 GB. At the user's request Whisper's last
    recordings ran with a pause between pairs (`--cooldown`, design row 40): 12 with none, 4 with 180 s, 4 with 45 s; the
    run was stopped and resumed at pair boundaries, so no pair was redone. `run.json` keeps the first start's commit
    (`4987491`); the resumes ran `334623a`, which only adds `--cooldown`.
- [x] 3.10 Gate M2 (data): every pair is `done`, or failures are explained. The user spot-checks one candidate transcript for each
      model.
  - Automated first: `make compare-smoke`, `make check`, CI green on the head.
  - Gate record `phase-2-uat-plan.md`; UAT file `questions/uat-m2.md` (judgement calls: the spot-checks).
  - `HANDOFF.md` for Milestone 3; reconcile `tasks.md`, record, UAT file, handoff and PR body; Copilot round on that head.
  - Done 2026-11-26: the user's spot-checks (`questions/uat-m2.md`) found no broken model; Granite's truncated cut is a
    filler loop, as expected. The pathologies they saw feed the open question on the pathology flags (design row 41, Open
    Questions), settled before task 4.4. Copilot skipped (credits low). The spike folder was deleted at the user's request.

## Milestone 3: alignment, spans and metrics

### 4. Evaluation core

- [x] 4.1 Normalization (D7): per-word `EnglishTextNormalizer`, raw-word back-references, and a full-string check for the
      `formatting` class. Test level: unit.
- [x] 4.2 Pivot alignment per segment with rapidfuzz opcodes, and the column merge with shared insertion columns. Unit tests for one
      inserter, two inserters at the same place, deletion, all-gap and determinism (spec "Multi-hypothesis alignment").
- [x] 4.3 Spans:
  - Find maximal non-unanimous runs, merge across a gap of up to 2 columns, and give each span a stable id and a time range.
  - Assign the classes `formatting`, `filler`, `minor` and `material`, using the function-word list.
  - Add the `domain_term` and `hallucination_suspect` tags.
  - Seed `compare/glossary.txt` from round-1 Q10.
  - Write `spans.jsonl`.
  - Test level: unit, plus a text-free check of the output.
- [x] 4.4 `vi compare metrics`:
  - Compute the pairwise WER matrix, unanimity, leave-one-out majority disagreement with one vote per family and `contested`
    columns, the quantization effect, span counts, pathology flags, confidence statistics and runtime.
  - Pathology flags on raw tokens and the repeated-character flag (design row 42, settled with the user 2026-11-26).
    `metrics.json` also holds the distribution of the longest repeated-character run per segment and model (counts only), so
    task 4.5 can set the threshold constant from the real run.
  - Unit tests: same-family models do not vote for each other, that a split family abstains, and the two-vote minimum; a
    filler loop and a punctuation loop are flagged on raw tokens, and a character run at and below the threshold.
  - Exclude partial recordings and list them.
  - Write `metrics.json`; a unit test checks that it is text-free.
- [x] 4.5 Run `vi compare metrics` on the real run. Set the repeated-character threshold from the run's distribution (row 42) and
      re-run if it changed. Report span counts per class to the user. If material plus minor spans exceed what the user is
      willing to review, reopen round-1 Q5 before Milestone 4.
  - Done 2026-11-26 on run `01a20aec-40bc-7516-a185-2815ba87a6ae` from the phase worktree (compose project `vi-compare-m3`,
    image `vi-compare:compare-m3`, the main checkout's data mounted as in 3.9, no `.env` read): 20 recordings, none
    excluded, 547 spans: formatting 0, filler 1, minor 145, material 401 (`domain_term` 12, `hallucination_suspect` 37).
    Material plus minor: 546, from 0 to 73 per recording. The first pass found a non-finite Whisper `avg_logprob` that made
    the mean NaN; fixed (`4daad81`) and re-run. Threshold: kept at 12 (design row 47). After the code-review fixes it ran
    again at `c8bb34f`: same spans, `domain_term` 10 (the inflection rule, row 48). After the gate M3 fixes (rows 51 and 52)
    at `2902bec`: 544 spans (formatting 0, filler 2, minor 144, material 398), 542 to review; the user chose to review them
    all (row 50). Counts reported to the user; whether
    they are reviewable is a gate M3 judgement call (4.6).
- [x] 4.6 Gate M3: run `make pre-pr`, `code-review` and the `architecture-docs-sync` check, and open the phase PR. The user
      confirms the span classes on a sample of about 10 spans across classes, chosen by the agent.
  - The agent picks the sample from text-free fields (class, tags, ids). The UAT file holds span ids and a command the user runs
    to print them; no span text is committed or read by the agent.
  - Gate record `phase-3-uat-plan.md`; UAT file `questions/uat-m3.md` (judgement calls: the span-class sample).
  - `HANDOFF.md` for Milestone 4; reconcile the records; Copilot round on that head.
  - Done 2026-11-26: the user agreed the span classes (`questions/uat-m3.md`, rows 50 to 53). Local gate on the rebased head
    (with the heavy suites run locally, tiered CI). Copilot rounds 1 to 4: 9 findings, all fixed with tests or answered
    (rows 54 to 58); round 4 had no open issue, and round 5 after its one fix was skipped at the user's choice.

## Milestone 4: adjudication

### 5. Review tooling

- [x] 5.1 `vi compare review-files`:
  - Blind labels `a` to `f`, shuffled per recording with a seed from the run id, and `key.json`.
  - Material span sections in the D10 layout, with `original_name` headings.
  - The minor batch table with grade, confidence, clip, default and answer columns.
  - Leave files that already hold grades alone unless `--force` is given.
  - Unit test: no model name appears in the files.
- [x] 5.2 The review-file parser and the answer grammar (blank, labels, `none: <text>`, `unsure`), for both sections and table rows,
      with strict errors naming the file and span. Test level: unit, including round trips.
- [x] 5.3 `vi compare clips`: a WAV per `low`-confidence or `unsure` span with 2 s of padding, linked from its section or `Clip` cell. Test level: unit on synthetic audio.
- [x] 5.4 `vi compare apply-review`: validate the files, map labels through `key.json`, and write `verdicts.jsonl` with
      `source: agent_default|user`. Refuse ungraded or unparseable files. Test level: unit.
- [x] 5.5 Gate M4 (code): run `make pre-pr`, `code-review` and the `architecture-docs-sync` check, and open the phase PR (see 6.5
      for the gate files; the phase is not merged before the data gate).
  - Done 2026-11-27: `make pre-pr` passed at `3be665b` (changed lines 99 %, no HIGH or CRITICAL from trivy); `code-review` (2
    important, 4 nits) and a `security-review` through a sub-agent (3 LOW) were fixed with regression tests (design row 65), then
    `make check` passed and CI was green at `7007a50`. Docs synced (`c8c897e`). Draft PR #28.

### 6. Grading and adjudication (operational)

- [x] 6.1 Agent grading pass on the user's request:
  - Fill the grade, confidence, severity, rationale and default fields for every span in every review file, without opening
    `key.json`.
  - Fan out one sub-agent per recording.
  - Then check consistency across files: the same severity for the same kind of error.
  - Done 2026-11-27 on run `01a20aec` (design rows 59, 60, 64, 66): 19 Sonnet graders (the 20th file has no span) filled all 542
    spans under `grading-rubric.md` without opening `key.json`. A text-free integrity check against a fresh render found 6
    altered non-field lines in one file, restored with the grades kept. The consistency reviewer read 96 spans and changed 5
    severities (`meaning` to `minor`). Confidence: high 235, medium 257, low 50; 9 spans graded `none`.
- [x] 6.2 Run `vi compare clips`, then hand the review files to the user with a summary: span counts per file, and the `low` spans
      that need listening.
  - Done 2026-11-27: 50 clips (one per `low` span, 5.5 min in all, none out of range), linked from their sections and rows;
    the summary went to the user.
- [x] 6.3 The user answers the review files.
  - Done 2026-11-28 in two passes. The user answered `default` for a reviewed span that keeps its default, now part of the
    grammar (row 67). At the user's request the agent rewrote answers into the grammar (`(labels)` to labels, `unknown` and
    `unclear` to `unsure`, notes moved to `answer-notes.md` in the run folder), removed one empty duplicate `**Answer:**` line,
    and cut extra clips on request (the user's picks, every `unsure`, none and comment item): 84 clips, renamed without colons.
    Each edit was checked text-free against a backup: only Answer and Clip values changed.
- [x] 6.4 Run `vi compare apply-review` until it passes. Fix only parse problems the user points out; never edit the user's answers.
      If it lists `unsure` spans, run `vi compare clips` again, let the user re-answer those spans, and apply again (D10).
  - Done 2026-11-28: the first run refused one answer (a `none:` typo, fixed by the user); the second passed: 542 spans, 542
    resolved, 0 unresolved, 398 from the user (every material span), 144 from the agent default (minor rows left blank).
- [x] 6.5 Gate M4 (data): verdicts have been applied for every recording.
  - Gate record `phase-4-uat-plan.md`; UAT file `questions/uat-m4.md` (judgement calls: the review answers themselves are the data
    gate; list anything else).
  - `HANDOFF.md` for Milestone 5; reconcile the records; Copilot round on that head.
  - Done 2026-11-28: verdicts applied for all 20 recordings (542 of 542 resolved). Gate record `phase-4-uat-plan.md`, UAT
    file `questions/uat-m4.md` (no judgement calls beyond the review). The user closed the gate without the heavy local
    suites (row 68). `HANDOFF.md` for Milestone 5 written; Copilot rounds on PR 28 in the gate record.
- [x] 6.6 Fingerprint the review inputs and the clips (Copilot round 2 on PR 28; design row 70; plan in
      `HANDOFF-phase-4-fixup.md`): a span whose id survives a `metrics` re-run with new text, bounds or class must not keep its
      old grades, answers or clip.
  - `key.json` schema 2 stores a sha256 per span of the fields the review file is rendered from; `review-files` refuses to
    keep a graded file whose spans changed, and `apply-review` refuses a span whose fingerprint differs (`key_invalid`). A
    schema-1 key (run `01a20aec`) is accepted without the check and the summary says so.
  - `clips/index.json` records, per clip, the span fingerprint, the padded range and the audio sha256; `clips` reuses a clip
    only when its entry matches and re-cuts it otherwise.
  - Test level: unit, with `test-planning` lens 11 for both new readers. No Copilot round (row 70).
  - Done 2026-11-28 (`05769d4`, review fixes `7d02f20`; row 71): `key.json` schema 2 with `inputs`, checked by `review-files` and `apply-review`;
    `clips/index.json`, checked before a clip is reused. Lens 11 tests for the `inputs`, index and span-bound readers. On run
    `01a20aec` (schema-1 key) `apply-review` gave 542 spans, 542 resolved, "20 recordings without input fingerprints", and
    `verdicts.jsonl` byte-identical.

## Milestone 5: downstream signals

This milestone needs only Milestone 2's data and can run alongside Milestone 4's review.

### 7. Tag agreement and pipeline signals

- [x] 7.1 `vi compare tag RUN` in the `cli` service (spec `downstream-signals`, design D16):
  - Eligibility and targets from the reviews, reached through `recordings.assigned_review_id` → `reviews.suggestion_id` →
    suggestion (a later re-tag may have created a newer pending suggestion; the assignment stays). Include `accept_new` and the
    skip reasons, with a new `no_input_hash` (null `input_sha256`).
  - Write a rebuild helper: row → `ClassifierInput` plus `render_messages`, with the stored classifier version's prompt template and
    `category_snapshot` (self-contained, so no `category_versions` lookup and no change to `voiceintake.tagging`), the folder hint
    from `recordings.source_folder` ("unknown" if null or blank), and the transcript text built as `prompt.transcript_text`
    does it. Check the result against `input_sha256`.
  - Get the chat model for the stored classifier version's `provider` and `model` through one factory (`init_chat_model`; LangChain
    only, ADR-0014), not `Settings.LLM_MODEL` (round-4 Q1 (a)); the factory is the one place that changes if
    `isolate-tagging-agent` lands first.
  - Run the production classifier graph on each model's excerpt `--repeats` times. Take the majority label, or `split`.
  - Write `tags.jsonl` (text-free). No content instrumentation: do not call `instrument_langchain()` (ADR-0016). The compare
    commands set up no telemetry exporter, so the graph's `vi.tagging.repairs` and `tagging.*` signals are not exported (design
    row 85); the runbook says so.
  - Handle `input_mismatch`, `no_input_hash` and `classifier_unavailable`, and the other skip reasons and model errors of the spec
    (`no_hypothesis`, `baseline_copy_mismatch`, `llm_auth_failed`, `schema_version_changed`, `llm_unavailable`, `invalid_output`,
    `provider_error`, `provider_failing`; design rows 78 and 79).
  - The validator's names: the current names of categories created at or before the suggestion (design row 73).
  - Write `tags-summary.json` with the figures and the noise floor (design row 74), `tags.jsonl` first and the summary last,
    each whole, the summary holding `tags_sha256` (design row 83).
  - `--dry-run`: counts and planned calls, no chat model, no file (design row 75).
  - Test level: unit and integration (test database) with the fake chat model `ScriptedChatModel` from `tests/tagging/fake_llm.py`,
    including "no table changes" and "runs without the `compare` extra". The `anthropic` SDK is never imported outside `tests/`.
- [x] 7.1a Tests for 7.1, one per spec scenario of `downstream-signals` (tag requirements), in `tests/compare/test_tag.py`:
  - integration (test database): each eligibility reason, undone assigned review, newer pending suggestion, target as stored
    after a category edit, `accept_new` target; input match and mismatch; unreadable baseline JSON or snapshot; the
    validator-name rule; the model from the classifier version; no table changes; dry run (counts, no chat model, no file, no
    API key);
  - unit: excerpt from segments (the `.md` is never opened), blank folder hint, snapshot used as stored, majority and `split`,
    a failed repeat, `--repeats 1`, the summary figures (agreement, differs from baseline, confidence to target, split by
    method), atomic output on an exception and on exit 2;
  - readers (lens 11), one test per malformed kind: `sample.json` and `run.json` missing, not an object, another run's id;
    a hypothesis missing, not an object, `segments` null or not a list, a pair not `done`; a `category_snapshot` not a list
    or an entry without `key`, `category_id`, `version`, `name`, `kind` or `description`;
  - failure paths: `classifier_unavailable` (unknown model, unknown provider), `llm_auth_failed`, `schema_version_changed`,
    `llm_unavailable` and `invalid_output` repeats; the `zebracorn` sentinel reaches no output file, stdout or error message;
    `instrument_langchain` is never called; no torch, transformers or faster-whisper import.
- [x] 7.2 `vi compare signals RUN`: the D16 figures per production (`model_name`, `model_version`) group from the database, written
      to `signals.json` (text-free). The discard rate excludes reviews with `undone_at` set, and fake-engine and fake-model rows are
      excluded. Test level: integration (test database) on seeded rows: one model and two model versions, an undone discard, fake
      rows, "no table changes" and "runs without the `compare` extra".
- [x] 7.2a Tests for 7.2 in `tests/compare/test_signals.py` (integration, test database), one per spec scenario: one model; two
      model versions; a re-transcribed recording (review counted with its suggestion's transcript); an undone discard in the
      discard and override rates; fake rows; a group without reviews (review rates null); null `rtf` rows; null `model_name`
      rows counted outside the groups; overrides by bucket and method; run folder missing; atomic write; `zebracorn` in a note
      and a category name reaches no output; no table changes.
- [x] 7.3 Gate M5 (code): run `make pre-pr`, `code-review`, `security-review` (excerpts sent to the Anthropic API, API calls) and
      the `architecture-docs-sync` check, and open the phase PR.
  - Automated first: tests on a throwaway stack with the fake chat model; CI green on the head.
  - Gate record `phase-5-uat-plan.md`; UAT file `questions/uat-m5.md` (judgement calls: acceptance of the real run's numbers, if
    7.4 ran).
  - `HANDOFF.md` for Milestone 6; reconcile the records; Copilot round on that head.
- [x] 7.4 Operational step, on the user's request: run `make compare-cli ARGS="tag RUN"` and `make compare-cli ARGS="signals RUN"`
      on the real run. Report the call count, the tokens and the noise floor.
  - Done 2026-12-06 on the user's go-ahead, read-only, in one-shot `cli` containers (`--no-deps`, image `vi-py:compare-m5`):
    dry run (20 of 20 eligible, 360 planned calls), `signals`, then `tag`: 360 calls, 0 failed repeats, 0 repairs, 715,578
    input and 119,755 output tokens; noise floor 0.10 (baseline repeats) and 0.10 (baseline against the stored suggestion).
    Results in `phase-5-uat-plan.md` section 5.

## Milestone 6: report and close-out

### 8. Report

- [x] 8.1 `vi compare report`:
  - Unblind the results.
  - Compute adjudicated meaning and minor errors per 1,000 words, the contested-span win rate, domain-term accuracy, the
    auto-resolved, overridden and unresolved counts, the agent-user agreement and the quantization section.
  - Apply the decision rule (D11). Tag agreement is information only and does not change the rule (round-4 Q4 (a)).
    Unit tests for a candidate win, a baseline win, each tie-break, and a win within noise.
  - Compute the bootstrap intervals with a seed from the run id, and test that they are reproducible.
  - Add the tag-agreement section next to its noise floor, short (design row 82: not a strong signal), split by review method
    with the anchoring caveat, and the pipeline signals, every group shown (row 86). A missing `tags-summary.json` (design row 74) or `signals.json` gives a note in its section instead, and so does a schema 2
    summary whose `tags_sha256` does not match `tags.jsonl`; a schema 1 summary is shown with an unchecked note (row 84). Unit-test the "within the tagger's noise"
    note.
  - State the shared-error blind spot, the cut-context caveat and the number of chunks the baseline dropped as empty (D3).
  - Exit 2 and list the remaining recordings when adjudication is incomplete.
  - Inputs (design row 86, lens 11): unit tests that each core-input problem exits 2, names the file and writes nothing
    (`metrics.json` missing, unreadable, another run, a field it takes missing, null, a bool, NaN or infinite; a
    `spans.jsonl` line unreadable, a duplicate id, counts that differ from `metrics.json`; `verdicts.jsonl` unreadable, a
    verdict for an unknown or ungraded span, a duplicate, a model not in the run, an unknown status, severity or source),
    and that each `tags-summary.json` and `signals.json` problem (missing, unreadable, another run, unknown schema, a figure
    missing or not a finite number) gives its section's note while the report is still written. Unresolved spans are
    counted apart.
  - `report.md` only: the appendix of deciding spans (row 86); a unit test that `report-aggregate.md` has none.
  - Every `signals.json` group shown, `small.en`-like groups with `n/a` rates (row 86).
  - Verdicts tied to their spans (rows 90 to 92, found in review): `apply-review` writes `span_sha256` for a recording whose
    inputs it checked; `report` refuses a verdict whose fingerprint is not its span's now, reads one without it unchecked and
    counts those recordings in the header, and never reads `key.json` (`test_each_verdict_carries_the_fingerprint_of_its_span`,
    `test_a_changed_span_is_refused_even_when_a_regenerated_key_json_matches_it`,
    `test_legacy_key_gives_the_same_verdicts_without_a_span_fingerprint`,
    `test_legacy_verdicts_without_span_sha256_are_read_unchecked_and_the_report_says_so_with_the_count`).
  - Test level: unit, plus an integration run on a seeded fixture run.
- [x] 8.2 `--aggregate-only`: write `comparisons/<run_id>/report-aggregate.md`; a unit test checks that it is text-free. `make compare-publish`
      copies it to `<DEST>/<run_id>.md`; `DEST` defaults to this change's `results/` folder (D11).
- [x] 8.3 Generate and publish the report on the real run, then present the recommendation and the main numbers to the user.
      State that the comparison stands in for the initial change's gate M2 `small.en` check (round-2 Q1).
- [x] 8.4 Move the model-key check into `evaluate._models`, so `metrics` refuses a `run.json` key that is not a folder name
      (design row 87). Unit test: `metrics` with `../other-run`, `.`, an empty key and a NUL byte exits 2 with
      `manifest_invalid` and writes nothing; `tag`'s existing test still passes.

### 9. Docs and close-out

- [x] 9.1 `architecture-docs-sync`: update `docs/` with the `compare` container, image and volume and the `cli` mount (physical), the
      `vi compare` commands (interfaces), a runbook section "Comparing transcription models", and a new ADR "Reference-free model comparison by
      multi-model agreement and adjudication" (next free number: 0021 unless another open change took it). Add a pointer from ADR-0009 to this change. Create `docs/evaluations/transcription/`, link the first published result from it,
      and make it the `make compare-publish` default for later runs (D11). Add there a short account, in past tense, of how the
      transcription model was chosen (design row 82).
- [x] 9.2 Run a final `security-review` over the whole change (it also ran in M2 and M5) and the `code-review` skill on the diff.
      Run `make pre-pr` and open the phase PR.
- [x] 9.3 Hand the result over (design D14):
  - Give the user a short note with the recommendation, the bootstrap intervals, tag agreement and what adoption would involve.
    Adoption could mean a new pin for fp32 Parakeet, or a new engine, plus re-transcribing and re-tagging every recording.
  - Adoption is a follow-up change (round-4 Q3 (a)); it must supersede ADR-0009 ("no re-transcription"). If a switch is
    recommended, offer to propose it (`/opsx:propose`).
  - If the recommendation is to keep the production model, record that in ADR-0006 through `architecture-docs-sync`.
  - Re-check the dependency note in `openspec/changes/isolate-tagging-agent/proposal.md` (Impact): it names the chat-model factory's
    module and function as built, and the tests that cover `vi compare tag` (round-4 Q1).
- [x] 9.4 Gate M6: the user accepts the report. The change is then archived, and when the user says so the spec branch goes to
      `main` as one PR by squash (D14).
  - Gate record `phase-6-uat-plan.md`; UAT file `questions/uat-m6.md` (judgement calls: report acceptance).
  - No next phase, so the handoff is the adoption note from 9.3; reconcile the records; Copilot round on that head.
  - After the archive, point the first result's link in `docs/evaluations/transcription/README.md` at the change's archive
    folder (`results/` moves with it), and check every link.
  - Done: the user accepted the report on 2026-12-11 (row 93); PR 35 merged into the spec branch 2026-12-12; archived at the
    change close-out the same day; the squash into `main` follows (PR from the spec branch).
  - Close-out per `phase-lifecycle`: delete the phase branches and worktrees, update the memory.

## UAT judgement calls

Everything a test can check is a test. Only a person can decide these:

- Milestone 1: the model set and the run-time estimate (1.5).
- Milestone 2: spot-check one candidate transcript per model for plausibility (3.10).
- Milestone 3: the span classes on a sample of about 10 spans across classes (4.6), and whether the span counts are reviewable
  (4.5).
- Milestone 4: the answers to the review files, including `unsure` spans after listening to the clips (6.3).
- Milestone 5: whether the tag-agreement and pipeline-signal figures from the real run look plausible (7.4).
- Milestone 6: acceptance of the report and its recommendation (9.4), and whether to propose the adoption change (9.3).
