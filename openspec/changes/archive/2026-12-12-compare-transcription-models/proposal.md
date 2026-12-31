## Why

Phase 2 picked NVIDIA Parakeet-TDT 0.6B v3 on leaderboard numbers alone. Benchmarking was deferred to a later change: round-2 Q1 of
`add-voiceintake-initial-scope`, design D4, ADR-0006 and ADR-0009. Two things are needed:

- **A check of that choice** on the user's own speech, vocabulary and recorder.
- **A reusable way to judge any future model** before adopting it (round-2 Q2).

No ground-truth transcripts exist, so accuracy has to be estimated another way: from how models disagree, from human adjudication,
and from what the rest of the pipeline already records about each transcript. That includes the tag suggestions, the reviewer's
decisions, and the transcription and tagging metrics. Accuracy is the goal; transcription runs offline, so speed is not a criterion.

**Timing (round-2 Q2).** `add-voiceintake-initial-scope` went first, including M3 tagging and review. It is now archived and on
`main` (2026-11-22). This change therefore has a full pipeline's data to work with, including reviewed categories and the
reviewer's transcript-problem flags (that change's round 11, ADR-0015). This change's plan lives on
`spec/compare-transcription-models`, which was rebased onto that `main` on 2026-11-22.

The seed brief for this change is `transcript-model-compare.md` in this folder.

## What Changes

- Add an offline **model comparison** tool (`vi compare …`). It transcribes recordings with up to five candidate models besides the
  current production model, at most six models in total (round-1 Q11 raised the brief's limit of four to five; the user raised it
  to six on 2026-11-23, design row 25). The candidates for the
  first evaluation (design D2; round-1 Q1, Q2 and Q11) are:
  - **Parakeet v3 at full precision (fp32)**, through sherpa-onnx. Production uses the int8 build, so this measures what
    quantization costs.
  - **Whisper `large-v3`** (faster-whisper).
  - **Qwen3-ASR-1.7B.**
  - **IBM Granite Speech 5.0 2B.**
  - **Fluid Speech Pro** (FluidVoice), a fine-tune of Parakeet v3 through sherpa-onnx. It is in Parakeet's family, so it shares
    Parakeet's vote; if it wins, adopting it would be a drop-in swap of the production model files.

  The registry takes new candidates later without code changes elsewhere.
- **No re-run of the production model.** Its existing `done` transcripts are the baseline, and their segment boundaries are the
  shared cut list every candidate transcribes. A disagreement between models then comes from the model and not from where the audio
  was split.
- Add reference-free **metrics**:
  - a pairwise inter-model WER matrix;
  - a unanimity rate;
  - a leave-one-out majority disagreement rate;
  - pathology flags (dropped segments, loops and repeated-character runs on the raw text, length outliers);
  - model confidence, where a model exposes it.
- Add **discrepancy spans**. Hypotheses are aligned word by word, the regions where models disagree become spans, and each span is
  classified as formatting-only, filler-only, minor or material.
- Add an **adjudication workflow**. For each recording the tool writes a review file. The coding agent fills in a grade with a
  rationale for each span, and the user confirms or overrides it. Each span's default answer is the agent's grade, following the
  project's question-file convention.
- Add **downstream signals** from the pipeline's own data (new in round 2):
  - **Tag agreement:** each model's transcript is re-tagged with the exact classifier version behind the reviewed suggestion, and
    the result is compared with the category the reviewer chose. Repeat runs of the baseline measure the tagger's own noise.
  - **Pipeline signals:** a summary per production transcript model, from the database: transcription failures and real-time
    factor, tagging confidence, buckets and repairs, reviewer overrides, transcript-problem flags and discards. Run again after a
    switch, it compares the models before and after.
  - A list of further signals the pipeline could collect, with where each would be captured (design D15).
- Add a **report**: adjudicated errors per 1,000 words for each model, by severity, plus the other metrics, the downstream signals
  and a recommendation. The recommendation goes to the model with the fewest meaning-changing errors, with no margin (round-1 Q8).
  Bootstrap intervals show whether a win is within noise.
- Add a separate `compare` dependency extra, a `deploy/compare.Dockerfile` image and a `compare` Compose profile. The heavy ML
  dependencies (torch, transformers, faster-whisper) stay out of the production `vi-py` image.
- Add a git-kept, content-ignored `comparisons/` data directory for candidate transcripts, spans, review files, tag results and
  audio clips.
- **Not changed:** the production transcription pipeline, the `transcripts`, `tag_suggestions` and `reviews` tables (read only),
  `transcriptions/`, and ADR-0009 (no re-transcription). If the report recommends switching the production model, re-transcribing
  and re-tagging everything is acceptable (round-2 Q2). The switch itself is a follow-up change planned from the report (design
  D14).

## Capabilities

### New Capabilities

- `transcription-comparison`: candidate model set and provenance, the recording sample, the shared cut list from the production
  transcripts, candidate transcription runs (resumable, offline after model download), and the run manifest and output layout under
  `comparisons/`.
- `comparison-evaluation`: text normalization, multi-hypothesis alignment, discrepancy spans and their classes, reference-free
  metrics, the agent-graded and user-adjudicated review workflow, and the final report with its decision rule.
- `downstream-signals`: re-tagging each model's transcript against the reviewed categories, the tagger noise floor, and the
  pipeline-signal summary per production transcript model.

### Modified Capabilities

- `platform-runtime`:
  - the `compare` Compose profile and service;
  - the `cli` service's `comparisons/` mount;
  - the `compare` image in the build and the scans;
  - the `COMPARE_THREADS` setting.

  The pipeline's own behaviour is unchanged.

Read only, not modified: `transcription`, `note-tagging` (the classifier is called through its existing input type) and
`observability`. No transcript or prompt text goes into any signal (ADR-0016).

## Impact

- **Code:**
  - A new package `src/voiceintake/compare/` and a new `vi compare` Typer sub-app.
  - The tool reuses `voiceintake.stt` (audio decode, VAD settings) and `voiceintake.tagging` (the classifier graph), read-only.
    The classifier already accepts a stored tagging setup, so it needs no change.
  - New code rebuilds a suggestion's input from the stored rows and checks its hash (ADR-0015).
  - `SttEngine`, the worker and the tagging tables are untouched.
- **Dependencies:** a new optional extra `compare` (faster-whisper, transformers, CPU-only torch, rapidfuzz). The production image
  does not install it.
- **Runtime:**
  - A new `compare` service under a `compare` Compose profile. It mounts `raw-data/` and `transcriptions/` read-only and
    `comparisons/` read-write. It uses a separate `compare-model-cache` volume (about 17.4 GB of weights, measured by the
    spike). It needs no database and
    makes no network calls after `vi compare fetch-models`.
  - The sample, tag-agreement and pipeline-signal commands run in the existing `cli` service instead, which already has the
    database, the API key and the tagging code. It gains a `comparisons/` mount and reads the database in read-only transactions.
  - The chat model comes from one factory, so re-tagging can move to the tagging-agent container if `isolate-tagging-agent` lands
    first (round 4 Q1).
- **Network:** `vi compare tag` sends transcript excerpts to the Anthropic API, as production tagging already does.
- **Data:**
  - Audio, transcripts and the tagging tables are read only.
  - Transcript text and excerpts stay in `comparisons/` and never go into git. Only an aggregate report goes into this change's
    folder (round-1 Q7).
- **Host:** CPU only (Intel Core Ultra 5 125U, 14 threads, 37 GB RAM). The spike measured about 6 to 8 hours for all five
  candidates on the default 20-recording sample, Whisper `large-v3` about 4 of them, so a run goes overnight (design D4).
- **Depends on:** `add-voiceintake-initial-scope`, which is now on `main`:
  - the transcripts, the tagging and review data, and the round 11 review fields;
  - the `voiceintake.stt` and `voiceintake.tagging` code.
- **Related changes:** `isolate-tagging-agent` (where the API key lives), `harden-container-runtime` (read-only root filesystems)
  and `add-db-backup`. All of them edit `deploy/compose.yaml` (design "Related changes").
- **Docs:**
  - `docs/` gets the new container and volume, the `cli` mount, the CLI commands, a runbook section and an ADR for the evaluation
    method.
  - `AGENTS.md` lists `comparisons/` as a data directory.
