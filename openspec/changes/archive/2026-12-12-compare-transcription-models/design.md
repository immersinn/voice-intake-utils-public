# Design: compare transcription models

## Context

Phase 2 of `add-voiceintake-initial-scope` transcribes every recording with **Parakeet-TDT 0.6B v3**: int8 ONNX, through sherpa-onnx,
on CPU (that change's design D4, ADR-0006). The choice was made from leaderboard numbers. Benchmarking was deferred to "a later
change" (round-2 Q1), and ADR-0009 leaves any manual re-transcription to "the benchmark change". This is that change.

**Timing (round-2 Q2).** This change's work started only after `add-voiceintake-initial-scope` was finished and on `main`. That
is done: the initial change is archived at `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope/` and its specs are
in `openspec/specs/`. The pipeline now tags and reviews every recording. This change uses that data as a second, downstream view
of transcript quality (D15, D16), and its tool is meant to be run again for any future candidate model, not just once. The state
below was re-checked against the merged code on 2026-11-22 by the fold that rebased this plan onto `main`. The ADRs run to 0020;
0014 to 0018 matter here (LangChain only, rebuildable rendering, telemetry content rules, fakes, `VI_*` host paths).

- **Recordings:** 24 recordings on the live stack on 2026-11-22, migrations at head 0006. Each with a `done` Parakeet v3 transcript
  has `transcriptions/<recording_id>.{md,json}`. The brief, written earlier, said 16.
- **Round 11 as built:** `reviews.method` (`single` or `bulk`), `reviews.transcript_issue`, `reviews.note` (at most 500 characters),
  `tag_suggestions.input_sha256` and the counter `vi.review.decisions`. One field is new since the plan was first written:
  `reviews.undone_at` (migration 0006). Un-discarding a recording marks its discard review undone and queues a re-tag; the
  assignment is not restored.
- **Recording ids:** `recording_id` is a UUIDv7 (ADR-0003), and files and JSON are keyed by it. The recorder's original file name
  (for example `261109_1647`) is `original_name` in the transcript's `.md` front matter.
- **Superseded transcript:** one earlier `small.en` transcript is in `transcriptions/_superseded/`, for the recording originally named
  `261109_1647`.
- **Transcript JSON:** `{recording_id, engine, model, model_version, language, duration_s, segments:[{start, end, text,
  words:[{start, end, text}]}]}` (`src/voiceintake/stt/writers.py`). It holds no confidences.
- **Segments:** one segment per Silero VAD chunk of at most 30 s (`STT_CHUNK_MAX_S`). Task 1.2 verifies this.
- **Engine interface:** `SttEngine` (`src/voiceintake/stt/engine.py`) has a single implementation, `ParakeetEngine`.
  `create_engine` accepts `STT_ENGINE=parakeet`, and also `fake` (a `FixtureEngine`, which needs `VI_ALLOW_FAKES`, ADR-0017).
  There is no re-transcription path (ADR-0009 is Accepted).
- **Host:** Intel Core Ultra 5 125U, 14 threads, 37 GB RAM, Intel iGPU only. There is no CUDA, so everything here runs on CPU.
- **Production image:** `vi-py`, on python:3.14-slim. Its only ASR dependencies are sherpa-onnx, av and numpy.

The seed brief is `transcript-model-compare.md` in this folder.

- **Hard constraints from the brief:** no ground truth, the production Parakeet is not re-run, up to 20 recordings (now the
  default sample size, D3), and accuracy over speed. The brief allowed at most 4 models; round-1 Q11 raised that to 5 by adding fp32 Parakeet.
- **Fixtures:** three real recordings are committed in `tests/fixtures/audio/`: `01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3` (about
  86 s), `01a1fe8d-…` (about 10 s) and `01a1feb1-…` (about 14 s). Their content is personal: no test, fixture, log or message
  copies their words, and tests assert lengths, counts and timestamps only. A recording is added only when the user asks. Outputs
  never land in `tests/fixtures/`. The spike and `make compare-smoke` use them.
- **Review flow from the brief:** the agent grades each discrepancy first and the user confirms it, with the agent's grade as the
  default answer.
- **Pipeline data this change reads (from the initial change):**
  - `tag_suggestions`, with the classifier version, confidence, bucket and repairs;
  - `reviews`, with the action and final category, plus `method`, `transcript_issue`, `note` and `undone_at` (round 11 as built);
  - `tag_suggestions.input_sha256` (round 11);
  - `transcripts.rtf` and the job failures.

  The telemetry JSONL files rotate after about two and a half days (the initial change's design, Open Questions). So the database is the
  durable source, and telemetry is only a cross-check.

In this change, paths starting with `questions/` are relative to this change's folder.

## Goals / Non-Goals

**Goals:**

- Estimate the relative accuracy of the production Parakeet v3 (int8) and up to five other open models on the user's own recordings,
  without reference transcripts.
- Measure what int8 quantization costs Parakeet, by comparing it with the same model at fp32.
- Keep disagreements attributable to the models: same audio, same cuts, deterministic decoding and no prompts.
- Make human review cheap. Auto-resolve formatting and filler differences, batch the trivial ones, and give each material one the
  agent's grade.
- Produce a reproducible, text-free report with a stated decision rule.
- Use what the pipeline already records: the reviewed categories, tag confidence and the reviewer's transcript-problem flags. They
  are a second view of transcript quality, one that is about the uses the transcripts are made for (D15, D16).
- Make the tool reusable. A later candidate model is a registry entry and one run. Pipeline signals per production model version
  compare the models before and after a switch.

**Non-Goals:**

- Switching the production model, adding a production Whisper, Qwen or Granite engine, or re-transcribing production data. If the
  report recommends a switch, a follow-up change plans it. That change re-transcribes and re-tags every recording, which the user
  accepted in round-2 Q2.
- Prompting, hotwords or keyword biasing (round-1 Q3).
- Measuring speed as a criterion. Runtime is recorded for information only.
- Producing ground-truth transcripts. A user `none: <text>` answer is kept, but no WER is computed against it.
- UI pages. Review happens in Markdown files, like decision rounds.
- Capturing new pipeline signals. The ones the initial change's M3 needs are in its round 11. D15 lists further candidates for later
  changes.

## Decisions

### D1. Shape: an offline, file-based evaluation tool

The comparison is a separate tool, `src/voiceintake/compare/` and `vi compare …`, and not part of the pipeline.

- It reads `raw-data/` and `transcriptions/` and writes only to `comparisons/`.
- It has no API or UI.
- **Two services:**
  - The heavy part, candidate transcription and everything after it, runs in the `compare` service. That service has no database
    and no network after `fetch-models`.
  - The three commands that need the database run in the existing `cli` service, which has the database, the API key and
    `voiceintake.tagging`: `sample`, `tag` and `signals` (D16). They read in read-only transactions and write only to
    `comparisons/`.
- *Why:* ADR-0009 keeps production transcripts immutable, and the `transcripts` table allows one `done` row per recording. Writing
  candidate transcripts there would mean a schema change and a re-transcription path for a one-off study.
- *Alternative:* a `transcripts.variant` column. Rejected because it is a schema change for throwaway data.

```mermaid
flowchart LR
    DB[(database, read-only)] --> SAM["vi compare sample (cli)"]
    SAM --> SJ["sample.json"]
    SJ --> RUN
    RD[(raw-data/ ro)] --> RUN
    TR[(transcriptions/ ro)] -->|baseline + cut list| RUN
    MC[(compare-model-cache)] --> RUN
    RUN["vi compare run"] --> HYP["comparisons/RUN/hyp/MODEL/REC.json"]
    HYP --> MET["vi compare metrics"]
    TR --> MET
    MET --> MJ["metrics.json + spans.jsonl"]
    MJ --> RF["vi compare review-files"]
    RF --> REV["review/REC.md"]
    REV -->|agent grades| REV
    REV -->|user answers| REV
    REV --> CL["vi compare clips"]
    CL -->|"WAV for low and unsure spans"| REV
    REV --> AR["vi compare apply-review"]
    AR --> VJ["verdicts.jsonl"]
    VJ --> REP["vi compare report"]
    MJ --> REP
    HYP --> TAG["vi compare tag (cli, Anthropic API)"]
    DB --> TAG
    TAG --> TJ["tags.jsonl"]
    TAG --> TS["tags-summary.json"]
    TS --> REP
    DB --> SIG["vi compare signals (cli)"]
    SIG --> SGJ["signals.json"]
    SGJ --> REP
    REP --> OUT["report.md + aggregate copy in change folder"]
```

### D2. Model set for the first evaluation (round-1 Q1, Q2, Q11)

**Source of the figures.** The leaderboard figures come from a snapshot of the Hugging Face Open ASR Leaderboard taken on
2026-11-18, re-checked on 2026-11-23 (task 0.3). The re-check found two new small models. Fluid Speech Pro was added (row 25).
Rumble-2-Flash (`Reson8/Rumble-2-Flash`, a Qwen3-ASR-0.6B fine-tune, 6.60 / 13.14) is weaker than `qwen3-asr-1.7b` on both
figures and is not added.

- **Read them as a ranking only.** The board was revamped onto new datasets, so its numbers cannot be compared with those on model
  cards. Parakeet v3's card says 6.34, and the board now says 7.04. The board also marks every entry unverified.
- **"Conv"** is the board's private conversational set. It is the closest match to casual dictation.

| Key | Family | Model (HF repo) | Licence | Board avg / conv WER | Runtime | Role |
| --- | --- | --- | --- | --- | --- | --- |
| `parakeet-tdt-0.6b-v3-int8` | `parakeet` | `nvidia/parakeet-tdt-0.6b-v3`, the sherpa-onnx int8 build used in production | CC-BY-4.0 | 7.04 / 13.53 | existing transcripts | Baseline: FastConformer and TDT transducer |
| `parakeet-tdt-0.6b-v3-fp32` | `parakeet` | `csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3` (sherpa-onnx maintainer's fp32 export) at `5fcc0122fe87e8365e339e467af90c67b746218f`, the repo's newest commit (2026-11-07) | CC-BY-4.0 | n/a (board scores the NeMo model) | sherpa-onnx, CPU, same recognizer settings as `ParakeetEngine`; its own Hugging Face download path | The same model without quantization; isolates what int8 costs |
| `whisper-large-v3` | `whisper` | `Systran/faster-whisper-large-v3` (CTranslate2 conversion of `openai/whisper-large-v3`) at `edaa852ec7e145841d8ffdb056a99866b5f0a478` | MIT | 8.24 / 15.66 | faster-whisper, CPU, `compute_type=float32` | Encoder-decoder trained on web audio; most different from Parakeet |
| `qwen3-asr-1.7b` | `qwen3-asr` | `Qwen/Qwen3-ASR-1.7B-hf` at `bcd2b5b7f32b480ab5790554cfa8347f246a14f3` | Apache-2.0 | 6.15 / 12.29 | transformers, CPU, fp32 | Audio encoder with an LLM decoder; best small open model on the board |
| `granite-speech-5.0-2b` | `granite` | `ibm-granite/granite-speech-5.0-2b` at `ec49ca6b1a5e7e9176127e09cb303ab78cbacdf7` | Apache-2.0 | 6.68 / 14.56 | transformers, CPU, fp32 | A second LLM-decoder family, from a different lab and different training data |
| `fluid-speech-pro` | `parakeet` | `FluidVoice-Labs/fluid-speech-pro-onnx` at `fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581`, FluidVoice's own ONNX build of `FluidVoice-Labs/fluid-speech-pro` (released 2026-11-13, 0.63B); its fp32 files in normal mode | CC-BY-4.0 | 6.06 / n/a (vendor-reported, not verified by the board; no conversational figure) | sherpa-onnx, CPU, same recognizer settings as `ParakeetEngine` | A fine-tune of Parakeet v3 with an extra encoder block; tests whether a drop-in swap of the production model beats it (row 25) |

**Feasibility spike (task 1.3, 2026-11-23).** Every candidate was downloaded, loaded and run on Python 3.14.4 on the one committed
fixture (85.8 s, 17 VAD chunks of 0.8 to 9.9 s, 66.8 s of cut audio), one model at a time in its own process with 12 threads. None
failed, so no fallback is needed. One fixture is indicative only: each figure is one sample. The baseline int8 engine ran at RTF
0.198 with its production 8 threads.

| Key | Loads on 3.14 | Weights on disk | Peak RSS | RTF (over cut audio) | Output beyond text |
| --- | --- | --- | --- | --- | --- |
| `parakeet-tdt-0.6b-v3-fp32` | yes | 2.55 GB | 2.7 GB | 0.36 | token timestamps (word timestamps by the production grouping) |
| `whisper-large-v3` | yes | 3.09 GB | 14.6 GB, plus 2.7 GB in child processes | 4.81 | word timestamps and probabilities; `avg_logprob` and `no_speech_prob` per segment |
| `qwen3-asr-1.7b` | yes | 4.09 GB | 12.8 GB, plus 3.3 GB in child processes | 1.28 | none (timestamps would need the separate Qwen3 forced aligner) |
| `granite-speech-5.0-2b` | yes | 5.05 GB | 13.8 GB | 1.42 | none |
| `fluid-speech-pro` | yes | 2.67 GB | 2.7 GB | 0.34 | token timestamps, as fp32 Parakeet |

- **No empty cuts on the fixture:** the baseline dropped no chunk there, and no candidate returned empty text for a cut. The
  dropped-chunk count on real data comes from the run (D3, row 26).
- **D3 on the fixture:** `ParakeetEngine.transcribe` gave 17 segments whose spans equal the 17 non-empty chunks exactly. The
  user's recordings are checked by the run's VAD re-run (row 26).
- **fp32 against int8 on the fixture:** 9 of 17 cuts identical, 15 word edits against 183 int8 words, and fp32 has 10 more words.
  Fluid against fp32: 15 of 17 identical, 2 edits. The real run measures this properly; one fixture only hints that int8 costs
  something.
- **Fluid's extra block:** both encoder graphs have 24 conformer layers. Fluid's extra block is a pre-encode frame block between
  subsampling and the first layer (61 more graph nodes, 8 more initializers), and its ONNX metadata says the block is part of
  the encoder graph. So the ONNX build includes it and runs in the production recognizer unchanged. The repo also holds int8
  files and a "clean mode" that drops fillers and repeated words; neither is used (D5).

- **Why this set:**
  - With no ground truth, the method relies on models making *uncorrelated* errors (D9). The set covers three architectures from
    five labs.
  - The three Parakeet keys (int8, fp32 and Fluid Speech Pro) are one **family**. They will mostly agree, so they share one vote in
    the majority metrics (D9). Where int8 and fp32 differ, the difference is the cost of quantization. Because the cut lists are identical, nothing else can cause it.
  - If fp32 Parakeet or Fluid Speech Pro wins, adopting it needs no new engine: both run in the production recognizer (task 1.3).
    It is more than a pin, though. Both are Hugging Face snapshots whose weights sit in separate `.data` files that must be real
    files, while `model_cache` today fetches one sha256-checked int8 archive. The follow-up adoption change adds that download
    path next to `MODEL_PINS`.
  - Every licence permits local use, and every model is ungated.
  - The two LLM-decoder candidates are also the most accurate open models of a size that fits on CPU.
- **Models dropped:**
  - **`small.en`:** the initial change's round-2 baseline. It is weaker than every model above, and its errors would look like
    `large-v3`'s, so it would waste a slot. Gate M2 of the initial change handed this change a by-eye check of Parakeet against
    `small.en` on one recording (that change's design row 47, in the archive). Comparing Parakeet with four other models answers the question
    that check stood in for, and the report says so (round-2 Q1).
  - **Canary-Qwen 2.5B:** it shares Parakeet's FastConformer lineage, which makes its errors correlated with Parakeet's, and it was
    trained on clips of at most 40 s.
  - **Nemotron 3.5 Transcribe 30B:** best on the board, but it needs H100-class hardware.
  - **Cohere Transcribe:** gated.
  - **Voxtral:** weaker than the chosen models at a much larger size.
- **Whisper `large-v3` rather than `large-v3-turbo`:** accuracy is the goal and speed doesn't count. `large-v3` is slightly better on
  the board (8.24 against 8.75).
- **Fallbacks:** if a candidate fails the feasibility spike (task 1.3), it is replaced as follows, so every family still has one
  vote:

  | Candidate that fails | Replacement | Family |
  | --- | --- | --- |
  | Whisper `large-v3` | `distil-whisper/distil-large-v3.5` (MIT, 7.57) | `whisper` |
  | Qwen3-ASR or Granite | `mistralai/Voxtral-Mini-3B-2507` (Apache-2.0, 8.32) | `voxtral` |
  | fp32 Parakeet | none; the run goes ahead without it, and the quantization metric is absent | — |
  | Fluid Speech Pro | none; the run goes ahead without it. Only FluidVoice's own ONNX build counts: if FluidVoice has not published one, the model is skipped, with no third-party or self-made export and no NeMo build (row 27). Its Transformers weights leave out the extra encoder block, so they are not a stand-in either | — |

  Canary-Qwen is not a fallback, because it shares Parakeet's lineage. The spike's result is put to the user at gate 1.5, before
  Milestone 2.
- **The registry:** `src/voiceintake/compare/registry.py` pins each model's repo, family, commit revision, licence, library and
  decoding parameters (spec "Comparison model set"). The spike pinned the revisions in the table above (task 1.3), and
  `fetch-models` verifies them.
- **fp32 Parakeet download:** production's `ensure_model` and `Pins` (`model_cache.py`) fetch the sherpa-onnx GitHub release archives
  that `MODEL_PINS` lists, with a sha256 each. The fp32 export is a Hugging Face repo, so it cannot reuse them. `fetch-models`
  has its own Hugging Face download path for it. Only the recognizer settings and the token grouping of `ParakeetEngine` are reused.
- **Leaderboard re-check:** task 0.3 re-checks the D2 candidates against the current leaderboard, since the figures date from
  2026-11-18.

### D3. Shared cut list from the baseline

Each candidate transcribes exactly the baseline's segments, `[start, end]` from `transcriptions/<id>.json`. Each cut is decoded
independently, with no previous-text conditioning.

- **Why:**
  - Hypotheses can be aligned segment by segment, which is cheap and robust.
  - A difference cannot come from a different VAD split.
  - The production Parakeet is honoured as "not re-run".
  - fp32 Parakeet sees exactly the chunks the int8 baseline saw.
  - Every cut is at most 30 s. That fits Whisper's window and is well under Granite's limit of about 2 minutes and Qwen3-ASR's.
- **Trade-off:** Whisper and the LLM decoders lose cross-cut context, so they may score slightly worse than they would on a free run.
  Parakeet works under the same constraint, so the comparison stays fair. The trade-off is noted in the report.
- **Blind spot: chunks the baseline dropped.** Production drops a VAD chunk whose Parakeet text is empty (`build_segment` and
  `stitch` in `voiceintake.stt.parakeet`). Such a chunk is not in the cut list, so speech that only a candidate would have heard there
  is never seen. The transcript JSON does not record dropped chunks, and a gap between two segments may be silence or a dropped
  chunk, so the transcripts alone cannot give the count. **`vi compare run` therefore re-runs the production VAD** on each sampled
  recording and records two counts per recording in the manifest: VAD chunks with no baseline segment (dropped as empty) and
  baseline segments with no VAD chunk (a breach of the check below). The VAD costs seconds per recording. The cut list stays the
  baseline segments either way; the counts are information, and the report states the totals with this caveat (row 26). If the
  dropped count is material, a later run can also transcribe those chunks.
  - **Same VAD as production:** `SherpaVad` and then `limit_chunks`, with the pinned Silero model from `MODEL_PINS` and the
    install's `STT_CHUNK_MAX_S` (passed to the `compare` service; it is not a secret). The compare image shares `uv.lock` with
    `vi-py`, so sherpa-onnx is production's version. The manifest records the `STT_CHUNK_MAX_S` value and the sherpa-onnx version
    used. Transcripts made under another value or an older sherpa-onnx can split differently; the unmatched count shows it.
  - **Match rule:** the chunks are taken after `limit_chunks`, as production's segments are. A chunk matches a segment when both
    its start and its end are within one VAD window (512 samples, 32 ms) of the segment's. The window is a constant in code.
  - **The Silero file:** `fetch-models` puts it in the compare cache through a VAD-only fetch added to `model_cache` (the same
    sha256-checked download as `ensure_model`, without the int8 archive). `run` refuses to start with `model_not_cached` if it is
    missing. A VAD failure on one recording records null counts and the exception type for that recording, and the candidates
    still run on its baseline cut list.
- **Baseline identity:** the baseline is the group of production transcripts with the same (`model_name`, `model_version`).
  `model_name` is the `STT_MODEL` string (`nvidia/parakeet-tdt-0.6b-v3`) and `model_version` is `"sha256:"` plus the first 16
  characters of the pinned archive's sha256. The registry's baseline entry records that pair, and a run takes only recordings whose
  transcript matches it. Transcripts from an earlier model or pin are not mixed in.
- **Check:** the baseline segments are the VAD chunks. Task 1.2 confirmed it from the code on 2026-11-23: `stitch` writes one
  segment per chunk after the hard `STT_CHUNK_MAX_S` limit, spanning the whole chunk (not its words), and drops a chunk whose
  text is empty or whitespace with no placeholder; the recognizer still runs on it (`tests/stt/test_segment_layout.py`). The
  fallback, if real data ever disagrees, is to cut from the re-run VAD chunks instead of the baseline segments.
- **Audio:** audio is decoded once per recording with the production PyAV path (`decode_audio` in `voiceintake.stt.audio`, 16 kHz mono
  float32) and sliced in memory.
- **Sample (spec "Recording population"):** `vi compare sample` runs in the `cli` service, because it reads the review state. It
  takes up to `--limit` recordings (default 20, the brief's cap).
  - Reviewed, non-discarded recordings come first, so tag agreement (D16) covers the whole sample.
  - Within a group the order is seeded from the run id.
  - A random sample rather than the earliest recordings keeps the sample representative now that the pipeline has more data than
    the brief's 16.
  - Adjudication effort grows with the sample. The run covers only the sample, and review volume is checked at task 4.5.

### D4. Packaging and runtime

- **Dependencies:**
  - A `compare` optional extra in `pyproject.toml`: faster-whisper, transformers, torch and torchaudio (CPU wheels from the
    PyTorch CPU index, through `[tool.uv.sources]`), accelerate, rapidfuzz and huggingface-hub. torchaudio is there for Granite.
  - **Exact pins (row 30):** the libraries that produce the transcripts are pinned with `==` to the versions the spike ran:
    torch 2.11.0, torchaudio 2.11.1, transformers 5.24.0, accelerate 1.16.0, faster-whisper 1.2.1, ctranslate2 4.9.1 and
    tokenizers 0.23.3. ctranslate2 and tokenizers come in through faster-whisper and transformers and are listed so that a
    `uv lock --upgrade` cannot move them either. onnxruntime and sherpa-onnx stay on the production pins. rapidfuzz and
    huggingface-hub do not change a transcript and keep `>=` bounds; `uv.lock` holds them. Moving a pinned version is a deliberate
    change, and the manifest records the versions a run used (spec "Run manifest").
  - The torch CPU index is declared `explicit` and scoped to the `compare` extra, so no other dependency resolves from it. The
    project has no extras and no `[tool.uv.sources]` yet.
  - `uv.lock` covers the extra. The `vi-py` image keeps running `uv sync` without it (spec "Isolated runtime").
  - **Licences:** every new dependency needs coverage in `security/licenses.toml` (`deploy/license-check.py`).
  - **SPDX headers:** every new hand-written file, including `deploy/compare.Dockerfile`, gets an SPDX header (`make check`).
- **Image:** `deploy/compare.Dockerfile`, tagged `vi-compare:ci`. It builds from the same base as `vi-py` (python:3.14-slim-trixie,
  uv 0.13.8) with `uv sync --frozen --extra compare`. Compose names the image with `VI_IMAGE_COMPARE`.
  - **Python:** it stays on 3.14. The project has one `pyproject.toml` (`requires-python >= 3.14`) and one `uv.lock`, and the run id
    uses the stdlib `uuid.uuid7()`. A 3.13 image would need a second resolution, so it is not offered.
  - **Candidates on 3.14:** the spike (task 1.3) ran all five on 3.14.4, so none is replaced. If a later dependency update
    breaks one on 3.14, it is replaced from the D2 fallback list with the user's approval.
  - **Build and scan targets:** `make images`, `make trivy-image` and `make license-check-image` hardcode `vi-py:ci vi-ui:ci`, and
    all three gain the compare image (the licence check is part of `make pre-pr`). The CI jobs `docker-build` (`ci.yml`) and
    `trivy-image` (`security.yml`) gain it too.
  - **CI cost (round 4 Q2 (b), user 2026-11-23):** the compare image is several GB, so CI builds and scans it once up front, on
    the PR that adds it (and its throwaway-branch run, task 3.8), and after that only when the comparison code, the `stt` code it imports, its Dockerfile, `pyproject.toml` or `uv.lock` changes (row 38).
    The path filter is a step-level condition inside the existing `docker-build` and `trivy-image` jobs, so the required check
    names in `deploy/github/protect-main.sh` stay unchanged. `make pre-pr` builds and scans it at this change's gates.
  - **Weekly scan (user, 2026-11-23):** the scheduled and manually dispatched `security.yml` run also builds and scans the compare
    image, whatever changed, because a vulnerability can be published for packages already in an unchanged image. It gets the same
    steps as `vi-py` and `vi-ui`: the blocking scan, and the informational list of findings hidden by `--ignore-unfixed`
    (round 6 Q1 (c) of the initial change). A failure opens the usual `notify-on-schedule` issue.
  - Findings are fixed or accepted in `.trivyignore.yaml` with a reason and an expiry of at most 30 days, as for the other
    images. A container registry that holds and scans the project images on its own schedule is a backlog item (user's idea,
    round 4 Q2).
- **Compose:** a `compare` service under a `compare` profile. The header comment's profile list in `deploy/compose.yaml` gains
  `compare`.
  - Mounts: `raw-data/` and `transcriptions/` read-only, `comparisons/` read-write, and a `compare-model-cache` volume
    (`HF_HOME`). Measured by the spike: about 17.4 GB for the five candidates (fp32 Parakeet 2.55 GB, Fluid 2.67 GB, Whisper
    3.09 GB, Qwen3-ASR 4.09 GB, Granite 5.05 GB), plus the Silero VAD file. `fetch-models` downloads them all up front, and the run
    is offline.
  - **Spike cache kept:** the spike's downloads stay at `~/.cache/voiceintake-compare-spike/hf` at the pinned revisions, so
    Phase 2 can seed the cache from them instead of downloading again (user, 2026-11-23). fp32 Parakeet, Fluid and Whisper are
    real files from `local_dir` downloads under `hf/local/<name>`, with no symlinks; each file's commit is in huggingface-hub's
    `.cache/huggingface/download/*.metadata` there. Qwen3-ASR and Granite are in the hub layout under `hf/hub` (symlinks into
    `blobs/`, the commit as the `snapshots/<commit>` folder name). Seeding copies real files, resolving symlinks, and checks the commit against the
    registry before `fetch-models` counts a model as cached.
  - **Host paths (ADR-0018):** every host path uses a `VI_*` variable, as `VI_DATA_ROOT` does for the data folders, so throwaway
    stacks (`deploy/throwaway-stack.sh`) can move them. The service adds `VI_IMAGE_COMPARE`, a variable for the comparisons root
    and a variable for the model cache.
  - **Hardening:** `cap_drop: [ALL]` and `no-new-privileges`, like every other service. There is no `read_only` yet. The
    `harden-container-runtime` stub plans it, so the service names its writable locations now: `/tmp`, `HF_HOME` (the cache
    volume), and `TORCH_HOME`, `XDG_CACHE_HOME` and `HOME` on a tmpfs or the cache volume. Nothing else is written.
  - Runtime: user `HOST_UID:HOST_GID`, `HF_HUB_OFFLINE=1` except for `fetch-models`, `COMPARE_THREADS` (default 12), and the
    install's existing `STT_CHUNK_MAX_S` for the VAD re-run (D3).
- **Measured by the spike (task 1.3, 2026-11-23):**
  - **Python 3.14:** every candidate installs and runs on 3.14.4, with torch 2.15.0+cpu, transformers 5.24.0, accelerate 1.16.0,
    faster-whisper 1.2.1, ctranslate2 4.9.1, onnxruntime 1.32.0 and sherpa-onnx 2.0.1. They installed with the production pins as
    constraints, with no conflict and no production pin changed.
  - **torchaudio:** Granite's feature extractor needs torchaudio, so it joins the `compare` extra. Its last release is 2.11, which
    ships native libraries built for torch 2.11. Granite ran with torchaudio 2.11.1 against torch 2.15, a pairing PyTorch does
    not support. A second run checked the supported pair: torch 2.11.0+cpu, torchaudio 2.11.1+cpu, transformers 5.24.0 and
    accelerate 1.16.0 resolve together and import without warnings. Qwen3-ASR and Granite give output identical to the torch 2.15
    run on all 17 cuts, at the same RTF (1.23 and 1.44) and peak RSS. The user chose that supported pair at gate M1, with every
    output-relevant library pinned exactly (row 30; "Dependencies" above).
  - **Real files for the sherpa-onnx models:** onnxruntime refuses an external weights file that reaches it through the
    Hugging Face cache's symlinks ("External data path escapes model directory"). `fetch-models` therefore downloads fp32
    Parakeet and Fluid with `local_dir` into the cache volume (real files), not into the symlinked hub cache.
  - **Whole snapshots:** Granite's chat template is a separate `chat_template.jinja`; without it the processor fails with
    "tokenizer.chat_template is not set". `fetch-models` downloads each pinned snapshot in full, with no file patterns.
  - **Memory:** the peak is about 17 GB, from Whisper (14.6 GB in its own process plus 2.7 GB in child processes); Qwen3-ASR and
    Granite peak at about 14 to 16 GB. With one model loaded at a time this fits the 37 GB host next to the idle live stack. The
    plan sets no memory limit on the service; one added later (for example by `harden-container-runtime`) must allow about 18 GB.
  - **Run time:** 24 recordings hold 3,716 s of audio (1.03 h): 21 reviewed (3,685 s) and 3 discarded (31 s), read through the
    read-only API on 2026-11-23. The default sample of 20 reviewed recordings is about 3,500 s. On the fixture, 78 % of the audio
    lies in VAD chunks, and the five candidates' RTFs add up to 8.2. That gives about **6 to 8 hours** for the default sample: the
    lower figure scales by the cut audio, the upper by the whole duration. Whisper takes 3.7 to 4.7 h of it, Granite and
    Qwen3-ASR about 1 h each, and fp32 Parakeet and Fluid about 15 to 20 min each. All 24 recordings would take 6.6 to 8.5 h.
    Loading the models and the VAD re-run add minutes. The run resumes per recording and model (D6, row 29) and fits overnight.
    The user accepted the estimate and the accuracy-first settings at gate M1 (row 28).
    `config.py` reads `COMPARE_THREADS` so the adapters can set faster-whisper's `cpu_threads` and `torch.set_num_threads`.
    `COMPARE_THREADS` is the one setting this change adds; the other limits are constants (see "Constants and settings").
  - The service does not use the `x-py` anchor (which carries the shared `env_file`) or `py-env`. Those carry the database password
    and `ANTHROPIC_API_KEY`. It defines its own environment without secrets. `HF_HUB_OFFLINE=1` is the default, and `make compare`
    clears it only for `fetch-models`.
- **The `cli` service** (profile `tools`, built on `x-py`) mounts `raw-data/`, `transcriptions/` and `logs/` read-write and has no
  `comparisons/` mount today. It gains a read-write `comparisons/` mount for `sample`, `tag` and `signals` (D16). Those commands import only
  `voiceintake.compare` modules that need no `compare` extra. The heavy imports stay in the engine adapters, so they work in the
  production `vi-py` image.
- **Excluded from builds and scans:** `comparisons/` is added to `.dockerignore` next to the other data folders. Task 2.1 checks
  how the local gitleaks directory scan and `trivy fs` treat it.
- **Why a separate image:** the production image stays small and its scan surface unchanged. torch alone is larger than the whole
  `vi-py` image.

### D5. Candidate engines and decoding

`voiceintake.compare.engines` defines a `CutEngine` protocol:

```text
info -> ModelInfo
transcribe_cuts(audio: float32[16 kHz], cuts) -> list[CutResult]
```

A `CutResult` holds `text`, `words` (optional), `avg_logprob` (optional) and `no_speech_prob` (optional).

- **Why a separate protocol:** it leaves the production `SttEngine` alone. Promoting a winner to production is a follow-up change
  (D14).
- **Model settings:**

  | Model | Decoding |
  | --- | --- |
  | Parakeet fp32 | `sherpa_onnx.OfflineRecognizer.from_transducer(..., model_type="nemo_transducer", provider="cpu")` with the fp32 files and the same decoding settings as production `ParakeetEngine`; word timestamps by the same token grouping |
  | Whisper | `language="en"`, `beam_size=5`, `temperature=0`, `condition_on_previous_text=False`, `vad_filter=False` (the cut list already is the VAD), `word_timestamps=True` |
  | Fluid Speech Pro | As Parakeet fp32, with the fp32 files of `FluidVoice-Labs/fluid-speech-pro-onnx` (`encoder-model.onnx`, `decoder.onnx`, `joiner.onnx`, `vocab.txt` and their `.data` files) in normal mode, not clean mode (which drops fillers and repeated words) and not int8 |
  | Qwen3-ASR | Greedy decoding, `language=English`, no `context`, through the processor's transcription request; the `language … <asr_text>` prefix of the raw output is stripped |
  | Granite | Its default ASR prompt, greedy decoding (`num_beams=1`), no keyword list |

  The user confirmed Fluid's files and mode (row 31) and the token cap (row 32) at gate M1. The LLM decoders get a fixed cap of
  256 new tokens per cut, a constant in code; a 30 s cut of fast speech needs about half of that. A cut that reaches the cap keeps
  its text and is recorded as truncated in the manifest. The spike used 256 for Qwen3-ASR and 200 for Granite.

- **Run order:** each model runs over all recordings before the next model loads, to keep peak RAM to one model.
- **Recorded per pair:** processing seconds, real-time factor and peak RSS.
- **Fakes:** tests and smoke runs that need no real model use `FakeCutEngine`. The production `STT_ENGINE=fake` engine
  (`FixtureEngine`, ADR-0017) is not a candidate engine and is never in the registry; if it appears as a transcript's `engine` or
  `model_name`, those rows are excluded from the signals (D16).

### D6. Output layout

```text
comparisons/
  .gitkeep
  <run_id>/                      # UUIDv7
    sample.json                  # the recording sample, written by `vi compare sample` (cli), text-free
    run.json                     # manifest (spec "Run manifest"), text-free
    hyp/<model_key>/<recording_id>.json
    spans.jsonl                  # every span with class, tags, columns (contains text)
    metrics.json                 # text-free
    key.json                     # blind label → model key, per recording
    review/<recording_id>.md     # agent grades + user answers (contains text)
    clips/<rec>_<seg>_<span>.wav # on demand
    verdicts.jsonl
    tags.jsonl                   # re-tags per model and repeat (D16), text-free
    tags-summary.json            # tag figures and noise floor, read by the report (row 74), text-free
    signals.json                 # pipeline signals per production model version (D16), text-free
    report.md                    # full report (contains short excerpts)
    report-aggregate.md          # text-free copy, published to the change folder (D11)
```

The baseline is copied into `hyp/<baseline_key>/` (today `parakeet-tdt-0.6b-v3-int8`) when the run starts, so every later step reads one layout. Its provenance is
recorded in `run.json`.

**Resume (row 29).** The unit of work and of resume is one `(model, recording)` pair, that is one file under `hyp/`. An
interruption loses at most the pair in progress:

- A pair's output is written to a temporary file in the same folder and renamed into place, so `hyp/` never holds a partial file.
- Right after the rename, the pair is marked `done` in `run.json`, which is itself rewritten by temporary file and rename.
- `--resume` skips a pair only when it is `done` and its output file exists and parses. Every other pair runs again: one that was
  pending, running at the interruption, or failed, and a `done` pair whose file is missing. A leftover temporary file is deleted.
- `run` without `--resume` on a run that already has pair statuses exits 2 with `run_already_started` and changes nothing, so a
  repeated command never overwrites finished work.
- `--resume` exits 2 with `run_params_changed` if a model's revision, decoding parameters or library versions differ from the
  manifest, so one run never mixes outputs from two setups.

### D7. Normalization and alignment

- **Tokens:**
  - Raw words come from the segment `words` when they are present. Otherwise they come from whitespace-splitting the text.
  - Each raw word is normalized on its own with transformers' Whisper `EnglishTextNormalizer`.
  - A word that normalizes to nothing (punctuation or a filler) is dropped from alignment but kept for display.
- **Alignment:**
  - Within each segment, each candidate is aligned to the baseline with Levenshtein opcodes (rapidfuzz) over the normalized
    tokens.
  - The alignments are merged into a column sequence: a baseline token is one column, and candidate insertions between the same
    baseline tokens share columns in order. The k-th inserted word of each candidate goes in the k-th insertion column (spec
    "Multi-hypothesis alignment").
  - Ties go to the opcode order rapidfuzz returns, which is deterministic.
- **Why pivot alignment and not full ROVER word networks:**
  - There are six short hypotheses per segment and a human looks at every disagreement anyway.
  - Pivot alignment is simple, deterministic and easy to test.
  - The cost is that two candidates inserting different words at the same spot share a column, which is the behaviour we want for
    review.

### D8. Spans and their classes

The span rules (merge gap of 2 columns, the four classes and the two tags) are in spec "Discrepancy spans".

- **Formatting check:** a span is `formatting` when applying the full-string normalizer to each label's raw span text gives equal
  strings. This catches multi-word cases such as `twenty five` against `25`, which per-word normalization misses.
- **Function words:** a fixed list of about 60 function words, plus contractions such as `it's`/`it is`, decides the `minor` class.
  The list is in code, with tests.
- **Glossary:** `src/voiceintake/compare/glossary.txt` holds one term per line, seeded in round-1 Q10. A fuzzy match is a rapidfuzz
  ratio of at least 85 on the joined normalized span. A fuzzy hit that is only the term with a common English ending added or
  removed (`recorded` for `recorder`) is not a match (row 48).
- **Context for review:** the 12 raw words on each side of the span, taken from the same model's hypothesis. The context may cross
  segment boundaries.

### D9. Metrics: what each one tells us

| Metric | What it estimates | Caveat |
| --- | --- | --- |
| Pairwise WER matrix | How far apart the models are; an outlier row points to a model unlike the rest | Not accuracy. Two models can agree and both be wrong. |
| Unanimity rate | Share of words that are probably right (every model agrees) | Correlated errors inflate it |
| Leave-one-out majority disagreement | A proxy WER against a pseudo-reference built from the other *families'* votes. Each family gets one vote, so the three Parakeet keys cannot outvote the others. A family whose members disagree (any two of them) abstains, and a majority needs at least 2 votes cast. Research on proxy references reports that the estimate improves as systems are added (arXiv 2502.12408, summarized, not read in full). | Biased towards the majority style. With four families only three can vote for each model, and two when Parakeet abstains. Contested columns are reported separately. |
| Quantization effect | What int8 costs Parakeet: int8 against fp32 WER, the spans where the int8 and fp32 keys have different normalized text, and which of them the verdicts favour | Covers only Parakeet; absent when fp32 is not in the run |
| Pathology flags | Dropped speech, hallucinated loops and repeated-character runs (on the raw text, row 42), length outliers; a truncated cut shows as a loop or an outlier, not as a flag of its own | Thresholds are heuristics |
| Confidence (Whisper) | Low `avg_logprob` and high `no_speech_prob` mark likely trouble | Hallucinations can have high confidence, so this only supports the other metrics |
| **Adjudicated errors per 1,000 words** | The headline estimate of accuracy on the spans where models disagree | Misses errors all models share; graded from text, with audio only for low-confidence spans |
| Domain-term accuracy | Handling of project vocabulary (OpenSpec, Postgres, sherpa-onnx, …) | Small sample |

Errors on which every model agrees are invisible to every metric here. The report says so plainly. The only remedy would be a
ground-truth sample, which is out of scope.

### D10. Adjudication workflow

The flow follows the brief and the project's question-file convention (Default and Answer lines).

1. `vi compare review-files <run>` writes `review/<recording_id>.md`, with sections for `material` spans and a batch table for
   `minor` spans (round-1 Q5).
   - **Headings:** span headings show the recording's `original_name`, the segment number and the span number, because those are
     readable. The span id in the data stays `<recording_id>:<segment>:<n>`.
   - **Minor table:** its columns are span, each label's text, `Agent grade`, `Confidence`, `Clip`, `Default` and `Answer`.
     Severity is always `minor`, and no rationale is written for these spans.
2. **Agent pass.** The user asks the coding agent to grade. The agent fills `Agent grade`, `Confidence`, `Severity`, `Rationale` and
   `Default` for every span, using only the review file's text.
   - It may fan out one sub-agent per recording, following the AGENTS.md sub-agent rule.
   - It must not open `key.json` (round-1 Q4).
   - It sets `Confidence: low` when the text cannot settle a span.
3. `vi compare clips <run>` cuts a WAV for every `low` span, so the user can listen to it (round-1 Q6). After the user pass, a
   second `clips` run covers spans the user answered `unsure`. The user may re-answer them, and a span still `unsure` is
   unresolved (spec "User adjudication").
4. **User pass.** The user goes through each file. A blank `Answer` accepts the default. The answer grammar is in spec "User
   adjudication".
5. `vi compare apply-review <run>` validates the files, maps labels to models through `key.json` and writes `verdicts.jsonl`.
6. `vi compare report <run>` unblinds the results and computes the adjudicated metrics and the recommendation.

A material span section looks like this:

```markdown
## 261115_0912 · seg 7 · span 2 · 03:12.4–03:15.0 · material, domain_term

| label | text |
| --- | --- |
| a | sherpa on its |
| b | sherpa-onnx |
| c | sherpa on its |
| d | Sherpa ONNX |
| e | sherpa on its |

- (a) …so the worker loads the model through **sherpa on its** and then runs the VAD…
- (b) …so the worker loads the model through **sherpa-onnx** and then runs the VAD…
- (c) …so the worker loads the model through **sherpa on its** and then runs the VAD…
- (d) …so the worker loads the model through **Sherpa ONNX** and then runs the VAD…
- (e) …so the worker loads the model through **sherpa on its** and then runs the VAD…

**Agent grade:** b, d
**Confidence:** high
**Severity:** meaning
**Rationale:** The sentence is about loading a model; "sherpa-onnx" is the project's inference library, and "on its" makes no sense here.

**Default:** (b, d)

**Answer:**
```

- **Blinding:** labels are shuffled per recording, so a model is not always `a`. This reduces the anchoring of both graders. It is
  imperfect, since formatting habits can give a model away, but it costs nothing.
- **Agent-user agreement:** the report includes the rate at which the user agreed with the agent. This tells us how far an agent-only
  pass could be trusted in future comparisons.

#### File formats (Phase 4, rows 61 to 63, 71)

`review-files`, `clips` and `apply-review` share these formats; the parser reads only the fields, never the texts back.

- **Inputs:** `review-files` reads the run checks of `metrics` (`sample.json`, `run.json`), `spans.jsonl` and `metrics.json`
  (`recordings_included`, `models`); it refuses a run without them (`spans_missing`, exit 2). Only `minor` and `material` spans
  go in the files.
- **Labels:** the run's model keys sorted, shuffled with `random.Random(seed)`, seed the first 8 bytes of
  `sha256("<run_id>:<recording_id>")`, and given `a`, `b`, … in that order. `key.json` is
  `{"schema_version": 2, "run_id": …, "recordings": {"<recording_id>": {"a": "<model key>", …}}, "inputs":
  {"<recording_id>": {"<span_id>": "<sha256>", …}}}`, written atomically; a regeneration computes the same key.
- **Input fingerprints** (task 6.6, rows 70 and 71): a span's fingerprint is the sha256 hex of the canonical JSON
  (`sort_keys`, compact separators, UTF-8) of the fields its entry is rendered from: `id`, `segment`, `n`, `class`, `tags`,
  `start`, `end`, `texts` and `context`. `review-files` writes the inputs of every recording it writes. A skipped, graded file
  is kept only when its stored inputs match its current spans (the same span ids, every fingerprint equal); otherwise, or when
  the stored inputs are unusable, it refuses with `key_invalid` and writes nothing (`--force` regenerates). `apply-review`
  checks every recording with stored inputs the same way and names each span that was added, removed or changed or whose
  fingerprint is malformed (`key_invalid`). A schema-1 key, or a recording without inputs, is kept and applied unchecked;
  `review-files` writes no inputs for it, and `apply-review`'s summary ends with `, N recordings without input fingerprints`.
- **File:** `review/<recording_id>.md`. A `# <original_name>` title, one line with the recording id, run id and the two span counts,
  and a short reminder of the answer grammar. Then one `##` section per `material` span and a `## Minor spans` table, both in time
  order (start, then span id). A recording with no reviewable span gets a file that says so.
- **Section heading:** `## <original_name> · seg <segment> · span <n> · <mm:ss.s>–<mm:ss.s> · <class>[, <tag>…]`. Segment and
  span numbers are the span id's, counted from 0, so `seg 7 · span 2` is `<recording_id>:7:2` (the ids gate M3 showed).
- **Section body:** the label table, the context list (`- (a) …<before> **<span text>** <after>…`), then the field lines
  `**Agent grade:**`, `**Confidence:**`, `**Severity:**`, `**Rationale:**`, `**Clip:**`, `**Default:**` and `**Answer:**`, each
  on its own line with its value after the colon. A label with no words in the span shows `(nothing)`. Text is escaped for
  Markdown (`\`, `|`, `*`, `_`, backticks).
- **Minor table:** columns `span` (`seg <s> · span <n> · <time range>`), one per label, `Agent grade`, `Confidence`, `Clip`,
  `Default` and `Answer`.
- **Values:** `Agent grade` is labels separated by commas, or `none`. `Confidence` is `high`, `medium` or `low`. `Severity` is
  `meaning` or `minor`. `Default` is the grade in parentheses, `(b, d)` or `(none)`. `Clip` is blank or
  `[clip](../clips/<recording_id>_<seg>_<span>.wav)` (row 67). Labels and keywords are read case-insensitively, with spaces ignored around commas; a label must be one of the
  file's.
- **Answers** (spec "User adjudication"): blank, `default` (row 67), labels, `none: <correct text>` (non-empty text), or
  `unsure`.
- **Graded:** a `material` span has every agent field but `Clip` filled; a minor row has `Agent grade`, `Confidence` and `Default`.
  `apply-review` refuses an ungraded span, an unparseable value, a missing, duplicate or unknown span, a missing review file or a
  `key.json` that does not map exactly the file's labels one to one onto the run's models (`review_invalid` or `key_invalid`,
  exit 2), naming every failing file and span id, and writes nothing (row 69).
- **Verdicts:** one line per reviewed span in `verdicts.jsonl`, written atomically: `span_id`, `recording_id`, `class`, `tags`,
  `status` (`resolved`, `unresolved` for `unsure`), `correct_labels`, `correct_models` (empty for `none`), `correct_text` (the
  `none:` text, else null), `severity`, `source` (`agent_default` for a blank answer, `user` otherwise, `default` included), `agent_grade` (models),
  `agent_confidence` and `answer` (the answer as parsed, normalized: `""`, `"default"`, `"a, c"`, `"none: <text>"` or
  `"unsure"`). The summary line and errors give counts and ids only. An
  `unsure` span is listed with a hint to run `clips`, and the command still exits 0.
- **Clips:** `clips` parses the files and cuts one 16 kHz mono 16-bit WAV per span with `Confidence: low` or answer `unsure`,
  from `max(0, start - 2)` to `end + 2` of the recording's audio (`sample.json` `audio_file`, checked against `audio_sha256`;
  `audio_changed`, exit 2). It decodes each recording once and fills only the `Clip` field or cell of that span, so every
  other byte of the file, the user's answers included, stays as it was.
- **Clips index** (task 6.6, rows 70 and 71): `clips/index.json` is `{"schema_version": 1, "clips": {"<clip file name>":
  {"span_fingerprint": …, "first": <s>, "last": <s>, "audio_sha256": …}}}`, `first` and `last` the padded range before the
  clamp to the audio's end, rewritten atomically after each recording's clips. A selected span's clip is reused only when the
  file exists and its entry matches the span's current fingerprint, padded range and the sample's `audio_sha256`; otherwise it
  is cut again (counted in `written`), and only clips that match are linked. An unusable index or entry counts as no match. A
  span now past the audio's end loses a clip left from an earlier cut, with its entry and its own link. Clips of spans `clips`
  does not select, and their entries, are never touched. Before any write, `clips` checks each recording it has clips to make
  against `key.json`'s inputs as `apply-review` does and refuses (`key_invalid`) a review file whose spans changed, or a key
  of an unknown schema or with unusable inputs; a missing or unreadable key, or a recording without inputs, is not checked. On run `01a20aec` the 542 clips would
  run 4.0 to 29.9 s (median 4.7 s; 68 over 10 s), so the segment-bound fallback of row 52 needs no cap.

### D11. Report and decision rule

The decision rule is in spec "Decision rule" (round-1 Q8):

- Recommend the model with the fewest `meaning` errors per 1,000 words, with no margin over the baseline. If that model is the int8
  baseline, the recommendation is to keep it.
- Break ties (equal at one decimal) by `minor` errors, then by pathology flags, then in favour of the baseline, then by the lower
  real-time factor.

There is no margin, so the report puts the noise next to the result instead:

- a 95 % bootstrap interval (over recordings, 10,000 resamples, seeded from the run id) for each model's rate and for its difference
  from the baseline;
- a plain note when the difference's interval includes zero.

These intervals are information for the follow-up change that decides on a switch; they do not change the recommendation. Tag
agreement (D16) is shown next to the recommendation in the same way, as information.
Real-time factor is printed and is used only as the last tie-break.

`report --aggregate-only` writes a text-free copy to `comparisons/<run_id>/report-aggregate.md` (round-1 Q7).

- The `compare` container can write only to `comparisons/`.
- A host-side `make compare-publish RUN=<run_id> [DEST=<dir>]` therefore copies that file to `<dir>/<run_id>.md`, where it is
  committed. While this change is active, `DEST` defaults to `openspec/changes/compare-transcription-models/results/`.
- That folder moves into the archive with the change. So task 9.1 moves the default to `docs/evaluations/transcription/` for
  later runs of the reusable tool, and the docs sync links the first result from there.

### D12. CLI surface

| Command | Does | Exit codes |
| --- | --- | --- |
| `vi compare models` | Lists the registry (key, repo, revision, licence, cached yes or no) | 0 |
| `vi compare fetch-models [--models K,…]` | Downloads and verifies pinned revisions (network) | 0 ok, 1 download failed |
| `vi compare sample [--limit N] [--recording ID]…` (cli) | Creates the run id and draws the sample (D3) | 0, 2 |
| `vi compare run RUN [--models K,…] [--resume]` | Candidate transcription of the sample | 0 all done, 1 some failed, 2 usage or precondition |
| `vi compare metrics RUN` | Alignment, spans and reference-free metrics | 0, 2 |
| `vi compare review-files RUN [--force]` | Writes the review files | 0, 2 |
| `vi compare clips RUN` | Cuts WAVs for low-confidence and `unsure` spans | 0, 2 |
| `vi compare apply-review RUN` | Validates answers and writes verdicts | 0, 2 |
| `vi compare tag RUN [--repeats N]` (cli) | Re-tags every model's transcript with the reviewed classifier version (D16; Anthropic API) | 0, 1 some skipped, 2 |
| `vi compare signals RUN` (cli) | Pipeline signals per production model version (D16) | 0, 2 |
| `vi compare report RUN [--aggregate-only]` | Writes the report | 0, 2 |

The commands run with `docker compose --profile compare run --rm compare vi compare …`, wrapped as `make compare ARGS="…"`. The three
commands marked (cli) run with `docker compose run --rm cli vi compare …`, wrapped as `make compare-cli ARGS="…"`.
`make compare-publish RUN=<run_id>` is a host-side copy (D11), not a `vi` command.

### D13. Testing

- **Unit tests:** normalization, alignment (insertions, deletions, all-gap columns), span merging and classes, the metrics, the
  review-file render-and-parse round trip, the answer grammar, the decision rule and manifest resume logic. They use small
  hand-written hypothesis fixtures and a `FakeCutEngine`, need no model, and count towards the 95 % changed-line gate.
- **Engine adapters:** kept thin. Each has a unit test with the library mocked at its call boundary. Real-model runs are a manual
  smoke target, `make compare-smoke`, which runs one model on one fixture clip. They are not part of `make check`.
  - **Own stack:** `make compare-smoke` runs as its own Compose project with its own data root and comparisons root, set through the
    `VI_*` variables (ADR-0018, `deploy/throwaway-stack.sh`). It never touches the live `comparisons/` or the live stack.
- **Audio fixtures:** the committed real recordings in `tests/fixtures/audio/` (Context). Their content is personal, so tests assert
  lengths, counts and timestamps only and never copy words. The README there gets a line for the new use.
- **No other real recordings in tests:** hypothesis fixtures for alignment, spans and review are hand-written text.
- **Downstream commands (D16):** `sample`, `tag` and `signals` are tested on fixtures and a throwaway stack or test database,
  with the fake engine and a fake chat model (agent choice A.3), the same pattern as the initial change's tagging tests. Only real
  runs read the live recordings and database, read-only, and only when the user asks. The tests cover:
  - the sample order and its reproducibility from the run id;
  - eligibility reasons, including `accept_new` targets, a null `input_sha256` (`no_input_hash`) and an undone discard;
  - the input-hash check;
  - majority over repeats and `split`;
  - that no table changes;
  - that `tags.jsonl`, `tags-summary.json` and `signals.json` are text-free.
- **Runtime and spec checks:**
  - The `compare` service is absent from the default profile.
  - `git check-ignore` covers `comparisons/`.
  - The mounts are read-only in the rendered `docker compose config`.
  - The decision rule's tie-breaks, the baseline-wins case and the bootstrap seed are tested.

### D14. Branching and timing (round-2 Q2 and "Anything else", replacing round-1 Q9)

```text
main  <-  spec/compare-transcription-models  <-  phase/compare-transcription-models/<N>
```

- **Spec branch, from `main`:** `spec/compare-transcription-models` was cut from `main` and holds this planning folder. This
  follows the AGENTS.md branching model and row 48 of the initial change (round 10 Q1, in the archive).
  - **Creating the branch:** the pre-push hook refuses every push to `spec/*`, branch creation included. On 2026-11-19 the user
    directed a one-time use of its documented exception (`ALLOW_MAIN_PUSH=1`). Every later change reaches the branch through a PR.
  - **Protection:** `deploy/github/protect-main.sh <repo> spec/compare-transcription-models` adds branch protection, as for the
    other integration branches. Running it is the user's call.
- **Rebase onto `main` done:** the initial change is complete, archived and on `main`. On 2026-11-22 the spec branch was rebased
  onto `main`, because spec branches keep linear history. This replaces the earlier plan of a sync PR that merges `main` in. The
  rebase brought the initial change's code, the round 11 review fields and the archived specs. The re-check of this design against
  them was done by the fold of 2026-11-22; what is left for task 0.3 is the leaderboard re-check of the D2 candidates.
- **Fold work:** the fold that carried this plan onto `main` lands through `chore/compare-transcription-models/fold-main`, a PR
  into the spec branch merged by rebase (agent choice A.5).
- **Phase branches:** each milestone gets its own branch, `phase/compare-transcription-models/<N>`, cut from the spec branch, and
  merged into it by rebase.
- **Phase gate:** a phase gate is the PR into the spec branch and runs `make pre-pr`.
- **To `main`:** one PR from the spec branch once this change is archived, merged by squash.
- **New CI pieces:** this change's Milestone 2 adds a new image and changes CI jobs, so its scaffold first gets one full CI run on a throwaway branch.
- **Adopting a winner (round 4 Q3 (a), user 2026-11-23):** this is a separate follow-up change, planned from the committed aggregate report
  (`results/<run_id>.md`). The initial change is archived, so it can no longer take the switch. The follow-up change includes:
  - the production engine or pin;
  - re-transcription of every recording, which supersedes ADR-0009 (Accepted, and it leaves re-transcription "to the benchmark
    change"), so the follow-up writes a new ADR;
  - re-tagging, with the suggestion supersede path the initial change already has.

### D15. Downstream signals: what the pipeline records and what it could record

The user asked for this list in round-2 Q2: what the pipeline already knows about transcript quality beyond the transcript itself.
"Use" says what this change does with each signal.

| Signal | What it says about a transcript | Where it is recorded | Status | Use |
| --- | --- | --- | --- | --- |
| Reviewed category against the suggestion | A wrong excerpt can push the tagger to a wrong category, which the reviewer then corrects | `reviews.action`, `final_category_id`; `tag_suggestions.best_category_id` | Initial M3 | Target label for tag agreement (D16); override rate (signals) |
| Tag confidence and bucket | A garbled excerpt tends to lower confidence | `tag_suggestions.confidence`, `bucket` | Initial M3 | Signals; confidence given to the target in D16 |
| Repair attempts | Garbled input can produce invalid output | `tag_suggestions.repair_attempts`, `validation_log` | Initial M3 | Signals (weak) |
| Bulk or single accept | A bulk accept is weaker evidence than a considered one | `reviews.method` | Round 11 Q1 of the initial change | D16 split by method |
| Undone discard | A discard that was reversed is not evidence that the transcript was unusable | `reviews.undone_at` (migration 0006) | Built after round 11 | Discard rate excludes reviews with `undone_at` set (signals) |
| Reviewer's transcript-problem flag and note | Direct human evidence of a mistranscription | `reviews.transcript_issue`, `note` | Round 11 Q2 | Signals; a flagged recording is a good review-file candidate |
| Classifier input hash | Lets an evaluation rebuild exactly what the tagger saw | `tag_suggestions.input_sha256` | Round 11 Q3 | Faithful re-tag check (D16) |
| Review decision counter | Override rates without a database query | `vi.review.decisions` | Round 11 Q4 | Cross-check only; telemetry rotates |
| Discards | Some discards are "transcript unusable", now told apart by the flag. An un-discard marks the discard review undone, queues a re-tag and does not restore the assignment. | `recordings.discarded_at` with `reviews.transcript_issue`, `reviews.undone_at` | Initial M3, round 11 | Signals; undone discards excluded |
| Transcription runtime and failures | Health, not accuracy | `transcripts.rtf`, `processing_s`; `jobs` | Initial M2 | Signals |
| Pathology flags on production transcripts (empty segments, loops) | Likely dropped or hallucinated speech | Computable from `transcriptions/` | Existing data | Not in `signals` yet; recorded in `openspec/backlog.md` (agent choice A.2) |
| **Transcript corrections** in the UI | The reviewer fixes the text, which gives a real reference and a true WER | Not recorded | Future change; in `openspec/backlog.md` | Would replace the reference-free estimate on corrected recordings |
| Audio played during review | The reviewer needed the audio, so the excerpt was unclear | Not recorded (a UI event) | Future; in `openspec/backlog.md` | Weak; worth it only with corrections |
| Time to decision | Hesitation | Not recorded | Future | Weak and noisy; not proposed |
| STT per-token confidence | The model's own doubt | Not in the transcript JSON. Whether sherpa-onnx exposes token log-probabilities for Parakeet is unchecked. | To check; in `openspec/backlog.md` | Would add a confidence for the baseline |
| Edits to downstream artefacts (issues, stories, articles) | How much generated text needed fixing | Downstream uses come later | Future | Long-term signal |

The future rows are not planned in this change. The ones worth keeping (corrections, audio played, token confidences, pathology
flags on production transcripts) go to `openspec/backlog.md` (agent choice A.2, row 16).

### D16. Tag agreement and pipeline signals (spec `downstream-signals`)

**Tag agreement.**

- **Question it answers:** would this model's transcript have led the tagger to the category the reviewer chose?
- **How:**
  - **Eligibility:** for each sampled recording, `vi compare tag` follows `recordings.assigned_review_id` to `reviews.suggestion_id`
    to the suggestion the reviewer saw. A later `vi tag --all` re-tag can create a newer pending suggestion while the assignment
    stays, so the newest suggestion is not the one used. A recording is eligible when that review is not a discard. A review with
    `undone_at` set does not count as a discard. Skip reasons include `no_input_hash` (`input_sha256` is null).
  - For an eligible recording, `vi compare tag` rebuilds the classifier input of that suggestion: the same classifier version
    (provider, model, prompt template, `n_chars`, schema version, category snapshot with the same keys, and the folder hint).
    The folder hint is `recordings.source_folder`, or `unknown` when it is null or blank.
  - It checks the rebuilt baseline input against `input_sha256`: the sha256 of the first model call's messages serialised as
    `[{role, content}]` JSON (`prompt.py`).
  - It then runs the production LangGraph classifier on each model's excerpt, `--repeats` times (default 3).
  - It writes nothing to the database.
- **Reading it:**
  - **Excerpt only:** only errors inside the first `n_chars` characters can matter. Agreement is a coarse signal next to the
    span-level verdicts, not a replacement.
  - **Anchoring:** the reviewer saw the baseline-derived suggestion, which favours the baseline. The report states this and splits
    the figures by review method.
  - **Tagger noise:** the baseline's repeats, and their agreement with the stored suggestion, give the noise floor. A difference
    smaller than it is reported as noise.
  - **Decision weight:** information only; it doesn't change the D11 rule (round 4 Q4 (a), user 2026-11-23).
- **Cost:** up to 20 recordings × 6 models × 3 repeats, so about 360 Haiku calls, plus repairs. Each call sends an excerpt to the
  Anthropic API, as production tagging does.
- **Where it runs (round 4 Q1 (a), user 2026-11-23):** in `cli`, which already has `ANTHROPIC_API_KEY` and the tagging code. The `compare`
  service has no secrets and no network after `fetch-models` (D4). The chat model comes from one factory in the comparison code,
  so that if the stub change `isolate-tagging-agent` lands first, only that function changes to call the agent container. Both
  plans record the dependency (see "Related changes"); task 9.3 re-checks the note in `isolate-tagging-agent` at close-out.
- **No code seam in `voiceintake.tagging`:** the merged classifier needs none.
  - `Classifier.run(ClassifierInput)` (`tagging/graph.py`) already takes `prompt_template`, `categories`, `n_chars`, `provider`,
    `model` and `folder_hint`, and the graph reads no database or files.
  - `classifier_versions.category_snapshot` is self-contained: it stores `{key, category_id, version, name, kind, description}`,
    so no `category_versions` lookup is needed. Keys `C1..Cn` come from sorting the categories by id. The validator also needs
    `existing_names`, all category names.
  - **Excerpt:** production reads the transcript JSON, not the `.md`. `prompt.transcript_text` joins the segment texts and
    collapses whitespace, and `render_messages(prompt_template, n_chars, category_snapshot, folder_hint, text)` cuts to `n_chars`.
    A candidate's text is built the same way from its hypothesis segments.
  - **Rebuild helper:** nothing rebuilds a suggestion's input from stored rows yet (tests do it in `tests/tagging/test_graph.py`).
    This change writes the helper (task 7.1) in the comparison code. ADR-0015 requires that rendering code stays able to rebuild
    old versions, so the helper uses the production functions and does not copy them.
  - **Model:** the model comes from the stored classifier version's `provider` and `model`, not from `Settings.LLM_MODEL`
    (`worker/tag.py:create_chat_model` uses Settings). The factory calls `init_chat_model`, so access stays LangChain-only
    (ADR-0014).
- **Telemetry (ADR-0016):** `instrument_langchain()` is called only by the worker, and `compare tag` does not call it, so no
  content tracing is enabled. No excerpt, prompt, rationale or category text goes into a log, span or metric. The `vi compare`
  commands set up no telemetry exporter, so the graph's `vi.tagging.repairs` and `tagging.*` signals from a comparison run are
  not exported and production counts are unaffected (row 85; planned as "comparison runs add to those counts").

**Pipeline signals.**

- `vi compare signals` summarizes the D15 rows marked "initial M2", "initial M3" and "round 11", grouped by production transcript
  model and version. It reads them from the database, not from telemetry. Discard rates exclude reviews with `undone_at` set, and
  rows whose `engine` or `model_name` is `fake` are excluded from every signal.
- With one production model it describes the baseline's downstream behaviour.
- After a switch, the same command gives one group per model, which is the before-and-after comparison a reusable evaluation needs.

### Constants and settings

A setting is for what an operator changes per install. Everything below is the same on every install, so it is a constant in
code (not in `Settings`, `.env` or the D18 key table): the glossary (`glossary.txt`), the candidate limit, the class names, the
function-word list, the merge gap and the default repeat count. The VAD match window (512 samples, D3) and the LLM decoders'
new-token cap (256, D5, row 32) are constants too. `COMPARE_THREADS` is the one new setting, because the right
thread count depends on the host; the VAD re-run reads the existing `STT_CHUNK_MAX_S` (D3).

### Related changes

Three stub changes overlap this one on Compose, configuration or CI. None blocks it.

- **`isolate-tagging-agent`:** moves the tagger into its own container, the only one holding the API key. It would make `cli` unable
  to call the model, which is why D16 gets the chat model through one factory. Whichever lands second updates that function. Both
  plans record the dependency: the stub's proposal (Impact) names the factory and says it moves it to the agent service and
  re-runs the `vi compare tag` tests on the new path (round 4 Q1, user 2026-11-23).
- **`harden-container-runtime`:** plans `read_only` root filesystems. The `compare` service is built to fit: `cap_drop` and
  `no-new-privileges` now, and its writable locations named (D4).
- **`add-db-backup`:** adds a `db-backup` service, a `backups/` bind mount and the `BACKUP_KEEP` and `BACKUP_SCHEDULE` keys. It
  shares `deploy/compose.yaml`, the configuration table in `docs/interfaces.md`, `docs/runbook.md` and the `platform-runtime`
  spec with this change. The edits are in different places; the later one rebases.

If two of them are in flight together, the one whose PR lands first sets the ordering; the other rebases and re-runs
`make check`.

## Risks / Trade-offs

- [Correlated errors: every model mishears the same word] → three architectures from five labs (the Parakeet family counts as one). The report states that shared
  errors cannot be seen.
- [Text-only grading by the agent can be wrong] → confidence levels, audio clips for `low` spans, user confirmation of every span,
  and the agreement rate in the report.
- [The baseline is int8 while the other candidates run fp32] → fp32 Parakeet is in the set (round-1 Q11), so the report can
  separate quantization from architecture.
- [Three Parakeet keys could triple-count Parakeet's view in the majority metrics] → one vote per family (D9). Unanimity still
  counts every model, so it is reported as "all six agree".
- [With three members the Parakeet family abstains more often, so more columns are `contested`] → the contested columns are
  reported separately (D9), and task 4.5 reports the real counts before review starts.
- [Fluid Speech Pro's figures are the vendor's, not the board's, and it has no conversational figure] → the comparison measures it
  on the user's own recordings, which is the point of the run.
- [The model repo ids `Qwen/Qwen3-ASR-1.7B-hf` and `ibm-granite/granite-speech-5.0-2b` come from research that was not independently
  checked] → task 1.3 checks each repo id, its licence and its revision before pinning it.
- [Cutting at the baseline's VAD boundaries removes context Whisper and the LLM decoders would use] → this applies to all models
  equally and is noted in the report.
- [Python 3.14 support for torch, transformers or Qwen3-ASR code] → the spike in task 1.3 found none blocked (D2, D4). The
  remaining 3.14 risk is torchaudio, whose last release is built for torch 2.11; the supported pair torch 2.11 + torchaudio 2.11
  runs both LLM decoders unchanged and is pinned exactly (D4, row 30).
- [CPU runtime: 2B-parameter fp32 decoders and Whisper `large-v3` on a 15 W laptop CPU] → measured by the spike: RTF 1.3 to 1.4
  for the LLM decoders and 4.8 for Whisper `large-v3`, about 6 to 8 hours for the default sample (D4). Runs resume per
  recording and model (D6), one model is loaded at a time, speed is not a criterion, and the run is scheduled overnight.
- [Review volume: hundreds of spans over a 20-recording sample, more with six models] → formatting and filler spans are auto-resolved, minor spans are batched and
  every span has a default. Task 4.5 reports the real span counts before review starts, and reopens round-1 Q5 if the volume is
  too high.
- [Leaderboard figures are unverified and on a revamped board] → they are used only to choose candidates. The decision comes from
  the adjudicated results on our own data.
- [Tag agreement favours the baseline: the reviewer saw its suggestion] → stated in the report, split by review method, and
  information only (D16).
- [The tagger is not deterministic] → repeats per pair and a noise floor from the baseline's repeats (D16).
- [The classifier model of an old classifier version is retired by the provider] → `classifier_unavailable`; the report's tag
  section is then absent, and the span verdicts still decide.
- [The tag re-run rebuilds old inputs, and rendering code may drift] → no seam is needed in `voiceintake.tagging` (D16), but the
  rebuild helper is new code. It reuses the production functions, and the input-hash check catches drift (ADR-0015).
- [`isolate-tagging-agent` removes the API key from `cli`] → the chat model comes from one factory (D16); the swap is one function.
- [The torch image brings many CVE reports and slows CI] → the build and scan run only when the compare image's inputs change (row 38),
  and at this change's gates (D4, round 4 Q2). Findings are fixed or accepted with an expiry of at most 30 days.
- [Comparison re-tags add to production telemetry counts (`vi.tagging.repairs`, `tagging.*` spans)] → not as built: the compare
  commands export no telemetry (row 85); no content is traced (ADR-0016).
- [A run sees a stale or fake transcript] → the baseline is grouped by (`model_name`, `model_version`) (D3), and `fake` rows are
  excluded from the signals (D16).
- [Transcript text leaking into git] → `comparisons/` is content-ignored, and only the `--aggregate-only` report is committed. The
  existing gitleaks scan does not catch prose, so the text-free property is tested (spec "Aggregate-only report is text-free").

## Migration Plan

This is additive. No schema migration. The only change to a production service is the `cli` service's `comparisons/` mount.

- **Rollback:** remove the `compare` profile, image and extra.
- **Results:** they live in `comparisons/` and in the committed aggregate report.
- **If a switch is recommended:** a follow-up change plans it (D14): the production engine or pin, re-transcription of every
  recording (superseding ADR-0009) and re-tagging. This change's task 9.3 writes the handover note.

## Resolved decisions

Rounds 1 and 2 (`questions/round-1-scope.md`, `questions/round-2-follow-ups.md`) were answered by the user on 2026-11-19. Round 3
was replaced unanswered by round 4 (`questions/round-4-design-decisions.md`), answered by the user on 2026-11-23: no veto of the
agent choices (rows 15 to 19), and the recommended option for each design question (rows 20 to 23). Gate M1
(`questions/uat-m1.md`) was answered by the user on 2026-11-23 with the default for all five items (rows 28 to 32); row 33
records how two of those answers are built.

| # | Decision | Round / source |
| --- | --- | --- |
| 1 | Model set: production Parakeet v3 int8 as the baseline, plus Whisper `large-v3`, Qwen3-ASR-1.7B and Granite Speech 5.0 2B (D2). | R1 Q1 (a) (user, 2026-11-19) |
| 2 | Whisper `large-v3`, not turbo. | R1 Q2 (a) (user, 2026-11-19) |
| 3 | No prompts, hotwords or keyword biasing. | R1 Q3 (a) (user, 2026-11-19) |
| 4 | Blind labels, shuffled per recording, for both grading passes; names revealed in the report (D10). | R1 Q4 (a) (user, 2026-11-19) |
| 5 | Formatting and filler spans auto-resolved, minor spans batched, material spans one section each (D10). | R1 Q5 (a) (user, 2026-11-19) |
| 6 | Low-confidence and `unsure` spans get a WAV clip (D10). | R1 Q6 (a) (user, 2026-11-19) |
| 7 | Only the text-free aggregate report is committed, to `results/` (D11). | R1 Q7 (a) (user, 2026-11-19) |
| 8 | Recommend the model with the fewest meaning errors per 1,000 words, with no margin; bootstrap intervals are information only (D11). | R1 Q8 (b) (user, 2026-11-19) |
| 9 | *Replaced by row 13.* Was: spec branch cut from `spec/add-voiceintake-initial-scope`, adoption planned in that change. | R1 Q9 (a) (user, 2026-11-19) |
| 10 | Glossary as proposed. | R1 Q10 (default list) (user, 2026-11-19) |
| 11 | fp32 Parakeet added as a fifth model, keeping Granite; the two Parakeet keys form one family with one vote (D2, D9). | R1 Q11 (b, plus Granite) (user, 2026-11-19) |
| 12 | `small.en` stays out; the five-model comparison (six since row 25) stands in for gate M2's by-eye check, and the report says so (D2). | R2 Q1 (a) (user, 2026-11-19) |
| 13 | The initial change finishes first, M3 included. `spec/compare-transcription-models` is cut from `main` and holds the plan. No work starts until the initial change is on `main`; the spec branch is then rebased onto it (done 2026-11-22). A switch may re-transcribe and re-tag everything; adopting it is a follow-up change (D14, row 22). | R2 Q2 and "Anything else" (user, 2026-11-19); adoption: round 4 Q3 (a) (user, 2026-11-23) |
| 14 | The tool is reusable and adds downstream signals: tag agreement against the reviewed categories with a noise floor, and pipeline signals per production model version, run in the `cli` service (D15, D16). The data M3 must record for this is round 11 of the initial change. | R2 Q2 (user, 2026-11-19) |
| 15 | The sample is up to 20 recordings. Reviewed, non-discarded recordings come first, and the order within each group is seeded from the run id, so the same run id gives the same sample. `--limit` raises the number for a later run (D3). | Round 4 A.1 (agent choice, 2026-11-22; not vetoed, user 2026-11-23) |
| 16 | Signal ideas the pipeline does not record yet (transcript corrections, audio played during review, token confidences, pathology flags on production transcripts) go to `openspec/backlog.md`, not into this change (D15). | Round 4 A.2 (agent choice, 2026-11-22; not vetoed, user 2026-11-23) |
| 17 | Smoke tests and the tests of `sample`, `tag` and `signals` run on fixtures and throwaway stacks with the fake engine and fake chat model. Only real runs read live data, read-only, when the user asks (D5, D13). | Round 4 A.3 (agent choice, 2026-11-22; not vetoed, user 2026-11-23) |
| 18 | The `compare` service drops all capabilities, cannot gain privileges, mounts paths through `VI_*` variables and names its writable caches, ready for `harden-container-runtime` (D4). | Round 4 A.4 (agent choice, 2026-11-22; not vetoed, user 2026-11-23) |
| 19 | Changes reach the spec branch through `chore/` and `phase/` PRs by rebase; the spec branch goes to `main` by squash (D14). | Round 4 A.5 (agent choice, 2026-11-22; not vetoed, user 2026-11-23) |
| 20 | Re-tagging runs in `cli` through one chat-model factory; the factory calls the agent container if `isolate-tagging-agent` lands first. The `isolate-tagging-agent` stub records the dependency (D16). | Round 4 Q1 (a) (user, 2026-11-23) |
| 21 | The compare image is built and scanned in CI once up front, on the PR that adds it, and after that only when compare code or its Dockerfile changes (step-level path filter, required check names unchanged), plus `make pre-pr` at this change's gates (D4). A registry for the project images goes to the backlog. | Round 4 Q2 (b) (user, 2026-11-23) |
| 22 | Adopting a winner is a follow-up change that supersedes ADR-0009 (D14). | Round 4 Q3 (a) (user, 2026-11-23) |
| 23 | Tag agreement is information only and does not change the decision rule (D11, D16). | Round 4 Q4 (a) (user, 2026-11-23) |
| 24 | The weekly scheduled (and manually dispatched) security run builds and scans the compare image too, whatever changed, so newly published vulnerabilities in an unchanged image are seen (D4). | Chat after round 4 (user, 2026-11-23) |
| 25 | Fluid Speech Pro (`fluid-speech-pro`, FluidVoice, a Parakeet v3 fine-tune, CC-BY-4.0) is a sixth model, in the `parakeet` family. A run takes up to five candidates besides the baseline (D2, D9). | Chat at task 0.3 (user, 2026-11-23) |
| 26 | `vi compare run` re-runs the production VAD on each sampled recording and records, per recording, the VAD chunks with no baseline segment (dropped as empty) and the baseline segments with no VAD chunk. The cut list stays the baseline segments; the report states the totals (D3). | Chat at task 1.2 (user, 2026-11-23) |
| 27 | Fluid Speech Pro is used only through FluidVoice's own ONNX build. If FluidVoice has not published one, the model is skipped: no third-party or self-made export and no NeMo build (D2). | Chat at task 1.3 (user, 2026-11-23) |
| 28 | The first run uses the five planned candidates. The estimate of about 6 to 8 hours for the default sample is accepted, with the accuracy-first settings (Whisper float32, beam 5) kept (D2, D4). | UAT M1 items 1 and 2 (a) (user, 2026-11-23) |
| 29 | An interrupted run resumes without redoing finished work, at the level of each recording's output file per model (D6). | UAT M1 item 2, answer text (user, 2026-11-23) |
| 30 | torch 2.11.0 with torchaudio 2.11.1, the supported pair the spike validated; the working versions are locked, like the model revisions (D4). | UAT M1 item 3 (a) (user, 2026-11-23) |
| 31 | Fluid Speech Pro uses FluidVoice's fp32 ONNX files in normal mode, not int8 and not clean mode (D5). | UAT M1 item 4 (a) (user, 2026-11-23) |
| 32 | The LLM decoders stop at 256 new tokens per cut, a constant in code; a cut that reaches the cap is recorded as truncated in the manifest (D5). | UAT M1 item 5 (a) (user, 2026-11-23) |
| 33 | How rows 29 and 30 are built: atomic writes per pair and per manifest update, `run_already_started`, library versions in the `run_params_changed` check (D6); exact `==` pins for torch, torchaudio, transformers, accelerate, faster-whisper, ctranslate2 and tokenizers (D4). | After UAT M1 (agent, 2026-11-23) |
| 34 | The compare model cache is seeded from a pre-downloaded folder by `vi compare fetch-models --seed-from DIR`: it copies each snapshot whose revision matches the registry (real files, symlinks resolved) and downloads the rest. `make compare-seed SEED=<host dir>` mounts DIR read-only at `/seed` and runs it (task 3.2, D4). | Chat at Phase 2 start (user, 2026-11-23) |
| 35 | `regex` (a transformers dependency, compare extra only) is `Apache-2.0 AND CNRI-Python`; the FSF lists CNRI-Python as GPL-incompatible. It is accepted by a scoped exception for that one package in `security/licenses.toml` (an `accepted` list on the exception entry), because it ships only in the local, never-distributed `vi-compare` image; CNRI-Python is not added to the allowed list. | Chat at Phase 2 start (user, 2026-11-23) |
| 36 | Phase 2 build choices: Compose variables `VI_IMAGE_COMPARE`, `VI_COMPARISONS_ROOT` (default `${VI_DATA_ROOT}/comparisons`) and `VI_COMPARE_CACHE` (named volume `compare-model-cache` or a host folder, like `VI_MODEL_CACHE`), throwaway override `VI_COMPARE_STT_CACHE`; `HOME=/tmp` (tmpfs), `TORCH_HOME` and `XDG_CACHE_HOME` on the cache volume; the comparisons root is `<parent of RAW_DATA_DIR>/comparisons`, not a setting; the image records its commit as `VI_GIT_COMMIT` (build arg); CI's compare steps run when `src/voiceintake/compare/` or `deploy/compare.Dockerfile` changes (git diff in a step, no new action); the extra's heavy libraries are imported only through `importlib` inside the adapters, so `make check` and CI run without the extra; the sample's seed is the run id's low 64 bits; Whisper's `avg_logprob` is the mean over a cut's segments and `no_speech_prob` the maximum; maximum cut lengths per library are constants (sherpa-onnx 60 s, faster-whisper 30 s, transformers 120 s). | Phase 2 build (agent, 2026-11-23) |
| 37 | Phase 2 build choices, registry and run: the cache holds each model as real files in `models/<key>/` with a `.vi-complete` marker naming the verified revision, and the Silero file in `vad/`; `fetch-models` verifies every file's size and each LFS file's sha256 against the hub listing before it writes the marker; `--seed-from` finds snapshots by revision (local-dir metadata or hub `snapshots/<rev>`), copies real files and never writes into the seed folder; `--models` checks the count of five before unknown keys, and the baseline key is refused as a candidate (`unknown_model`); `run` refuses a resume whose `STT_CHUNK_MAX_S` differs from the manifest's (`run_params_changed`), because the kept VAD counts were made under the old value; a `done` pair is skipped only when its file parses with a `segments` list; peak RSS is the process high-water mark (`ru_maxrss`), so it never falls between models of one run; processing time covers `transcribe_cuts` only. | Phase 2 build (agent, 2026-11-23) |
| 38 | The CI path filter for the compare image also covers `src/voiceintake/stt/**` (imported by the comparison code), `pyproject.toml` and `uv.lock` (the extra's pins), so a dependency bump is built and scanned on its PR, not first at the weekly run. Widens row 21. | Code review of PR 24 (user, 2026-11-23) |
| 39 | Review fixes in Phase 2: every `run` output path is built from the run folder, and a `sample.json` naming another run is refused (`sample_invalid`); the VAD re-run checks the audio sha256 too (`audio_changed` as its error); a candidate's output carries `language: null` instead of the baseline's; `make compare` and `make compare-seed` build the image first (`run --build`) so a run never uses stale code; the licence source scan installs the `compare` extra, so a compare package without licence metadata fails `make license-check`. | Code review of PR 24 (agent, 2026-11-23) |
| 40 | `vi compare run --cooldown SECONDS` (default 0) pauses between pairs so the laptop CPU can cool; the pause sits outside the timed section, so processing time and RTF are unchanged, and `run.json` records the latest start's value. The first real run used it for Whisper only (180 s, then 45 s). | During task 3.9 (user, 2026-11-23) |
| 41 | Gate M2 spot-checks: all five candidates read as plausible transcriptions; none is broken, so the five go into Milestone 3 unchanged. The user saw pathologies the M3 flags must catch: Whisper runs of one repeated character (punctuation, and a single letter that ends in an invented closing phrase), Granite's truncated cut as a filler loop, and deletions and substitutions that alignment will show as spans. How the flags see the first two is settled in row 42. | UAT M2 steps 1 and 2 (user, 2026-11-26) |
| 42 | Pathology flags see the raw text, because D7 drops fillers and punctuation before alignment: the 3-gram loop flag runs on raw tokens (whitespace-split, lower-cased, punctuation trimmed from each token's ends, fillers kept, an all-punctuation token kept as it is), and a new repeated-character flag marks one non-space character repeated many times in a row. Its threshold is a constant in code, set in task 4.5 from the real run's longest run per segment (counts only, no text). Truncated cuts from the manifest are not a separate flag. | Chat at Phase 3 start (user, 2026-11-26) |
| 43 | The blind review labels run `a` to `f`, one per model: the run has six models since row 25, and the spec and task 5.1 still said `a` to `e`. | Phase 3 start (agent, 2026-11-26) |
| 44 | `rapidfuzz` and `transformers` (without torch) are also in the dev dependency group, so `make check` and CI run the D13 unit tests on the real normalizer and aligner. `regex`, which transformers needs, is then in the dev environment too; row 35's scoped exception covers that use, which is never distributed either. The runtime code still imports both through `importlib`, so the production `vi-py` image stays without them. | Chat at task 4.1 (user, 2026-11-26) |
| 45 | The normalizer's British-to-American spelling map is openai/whisper's `english.json` (MIT), committed as `src/voiceintake/compare/english_spelling.json` at a pinned commit with its sha256 and licence note. transformers ships the normalizer class but not the map, and the faster-whisper model repo has no `normalizer.json`. | Chat at task 4.1 (user, 2026-11-26) |
| 46 | Phase 3 build choices: a normalized piece with no letter or digit is dropped (the normalizer keeps a bare `.` for `...`); a `words` list with no text falls back to the segment text; span ids `<recording_id>:<segment>:<n>` count both from 0, the segment being the cut index in `hyp/`; the `minor` rule allows one function-word insertion, deletion or substitution between every pair of models, and a segment empty in one model while another has words is `material`; fillers the normalizer keeps (`er`, `ah`, `huh` and a few more) are a fixed list in `lexicon.py`; a fuzzy glossary match compares a term with every window of the span of its word count, plus or minus one; raw tokens trim punctuation and symbols from their ends; the 3-gram loop counts overlapping occurrences; a segment counts as `empty` for a model only when more than half of the other models have words, and an empty segment is not also a length outlier; `contested_for` in `spans.jsonl` lists the models for which any column of the span is contested; `metrics.json` holds the longest-character-run distribution per model and the runtime from the `done` pairs only; `metrics` refuses with `run_not_started` (no `run.json` or no pair statuses) and `no_complete_recordings`, and lists excluded recordings with the reason `pairs_not_done`, `hyp_unreadable` or `segments_differ`. | Phase 3 build (agent, 2026-11-26) |
| 47 | The repeated-character threshold stays at 12, set from the real run (row 42): in its 664 segments per model no ordinary text has a run longer than 4 characters (Whisper's longest ordinary runs are 3 or 4, every other model's 2 or 3), and Whisper's two pathological runs are 220 and 444 characters. 12 sits well clear of both; it flags exactly those two segments. | Task 4.5 (agent, 2026-11-26) |
| 48 | A fuzzy glossary hit does not count when the span word and the term share a stem once a common English ending (`s`, `es`, `ed`, `d`, `ing`, `er`, `ers`) is removed from either; a doubled `s` is not an ending. `recorded` no longer tags `recorder`, nor `composed` `compose`; `sherpa onyx` still tags `sherpa onnx`, and `postgress` still tags `postgres`. Exact matches are unchanged. | Code review of PR 25 (user, 2026-11-26) |
| 49 | Code-review fixes in Phase 3: a hyp segment that is not an object, lacks its bounds or has a non-numeric confidence excludes its recording as `hyp_unreadable` instead of stopping the command; a JSON `null` text is empty, not the word `None`; runtime leaves out a `done` pair whose timings are not numbers; the 10th percentile of `avg_logprob` uses the inclusive method, so it never falls below the lowest value; the int8 and fp32 keys come from the registry. | Code review of PR 25 (agent, 2026-11-26) |
| 50 | Milestone 4 reviews all spans of the run in round-1 Q5's layout (row 5): 401 `material` sections and 145 `minor` table rows on run `01a20aec`. Round-1 Q5 is not reopened. | UAT M3 step 2 (a) (user, 2026-11-26) |
| 51 | The two-word discourse fillers `you know` and `I mean` count as filler, beside the hesitation tokens: a span that differs only in them is `filler` (auto-resolved). A `filler` span carries no `hallucination_suspect` tag. Single words such as `like` or `so` stay content. The gate sample's span 6 was Granite's lone `you know`. | UAT M3 step 1, span 6 (user, 2026-11-26) |
| 52 | A `words` entry that holds several words is split on whitespace, and its pieces carry no timestamps. Production Parakeet transcripts hold one entry per segment (row 53), so a span showed the whole segment's text in the Parakeet rows; gate M3's spans 2 to 4 read as dropped thoughts although the models differed by one function word. Span times then come from Whisper's word timestamps or the segment bounds. | UAT M3 step 1, spans 2 to 4 (agent, 2026-11-26) |
| 53 | Production bug, outside this change: `stt/parakeet.py` `group_tokens` starts a word only at the SentencePiece marker `▁`, which the sherpa-onnx Parakeet v3 tokens evidently lack, so each segment's `words` is one entry with one timestamp (565 of 664 int8 segments on run `01a20aec` hold several words, up to 56). Recorded in `openspec/backlog.md` and fixed by a separate chore from `main`; existing transcripts keep it (ADR-0009). | Gate M3 (user, 2026-11-26) |
| 54 | The quantization effect's `spans_differing` counts the spans where the int8 and fp32 keys' normalized texts differ, as WER does; a difference only in casing, punctuation or fillers is not a quantization error that matters for the decision. The spec's "texts" now reads "normalized texts". | Copilot round 1 on PR 25 (user, 2026-11-26) |
| 55 | Copilot round 1 fixes: `metrics` checks every model's segment bounds against the baseline's before aligning (a shifted cut is `segments_differ`, a bound that is not a number `hyp_unreadable`), and a word timestamp that is not a number is refused inside alignment, so it excludes only its recording. | Copilot round 1 on PR 25 (agent, 2026-11-26) |
| 56 | Copilot round 2 fixes: the `formatting` check widens the span over neighbouring columns that hold a number in any model, so `one hundred` against `100` (the normalizer maps `hundred` to `100` on its own) compares the whole number; a `formatting` span, like a `filler` one, carries no `hallucination_suspect` tag (spec updated); a fuzzy glossary window that overlaps a term-sized inflection of the term is not a match, so a neighbouring word cannot get `agent harnesses` past row 48; the quantization count strips fillers before comparing, as row 54 says. | Copilot round 2 on PR 25 (agent, 2026-11-26) |
| 57 | Copilot round 3: segment bounds and word timestamps must be finite numbers; NaN or an infinity excludes the recording as `hyp_unreadable`, so `spans.jsonl` and `metrics.json` stay strict JSON. | Copilot round 3 on PR 25 (agent, 2026-11-26) |
| 58 | `metrics` refuses a `run.json` whose `run_id` is not its folder's (`manifest_invalid`, exit 2), as `run` and `metrics` already do for `sample.json`: a copied manifest would mix in another run's pair statuses and timings. After this fix the PR merges on CI green without another Copilot round. | Copilot round 4 on PR 25 (fix: agent; no round 5: user, 2026-11-26) |
| 59 | The agent graders do not read the user's gate M3 notes (`questions/uat-m3.md`): they would unblind the sample's spans 2 to 10, and the spec limits grading to the review file's text. | Phase 4 start (user, 2026-11-27) |
| 60 | Task 6.1's graders are Sonnet 5.5 sub-agents, one per recording, by AGENTS.md's standing rule; the report's agent-user agreement then measures a Sonnet pass. | Phase 4 start (user, 2026-11-27) |
| 61 | The review-file format of D10 "File formats": labels from a seeded shuffle of the sorted model keys, headings carrying the span id's 0-based segment and span numbers, one field per line, a `Clip` field reserved in every section, Markdown-escaped text, and a parser that reads only the fields. | Phase 4 start (agent, 2026-11-27) |
| 62 | `verdicts.jsonl`'s fields and `apply-review`'s refusals as in D10 "File formats": a span is graded when every agent field is filled, an `unsure` answer gives `status: unresolved` on every apply (the user re-answers and applies again), and the command writes all files' verdicts or none. | Phase 4 start (agent, 2026-11-27) |
| 63 | `clips` cuts from the decoded recording (16 kHz mono 16-bit WAV, standard-library `wave`), checks the audio hash as `run` does, and edits only the `Clip` field or cell in place. The real run's clip lengths (4.0 to 29.9 s) need no cap on long Parakeet-only spans. | Phase 4 start (agent, 2026-11-27) |
| 64 | Grading consistency (task 6.1): every grader gets one shared rubric, `grading-rubric.md` in this change, with invented examples only. It defines `meaning` and `minor`, the error kinds and when to use `low`. Each grader reports back, text-free, every span's id, confidence, severity and error kind. The orchestrator tabulates kind against severity across the 20 files. One Sonnet reviewer then reads only the spans whose kind has mixed severities and brings them into line, giving its reasons. | Phase 4 start (agent, 2026-11-27) |
| 65 | Code-review and security-review fixes on PR 28: a non-blank line in a section that is not a field line is refused, so an answer typed under `**Answer:**` cannot be lost; `review-files` refuses (`key_invalid`) when a skipped, graded file's stored key entry differs from the recomputed one (the model set changed; `--force` regenerates); `clips` writes no empty clip for a span past the audio's end (counted `out_of_range`), counts only links it changed, refuses an `audio_file` outside `raw-data/` (`sample_invalid`), and may stop part-way on a decode error, a rerun resuming; bounded digits in the heading regexes. | Phase 4 code gate (agent, 2026-11-27) |
| 66 | Grading pass on run `01a20aec` (task 6.1). The 19 graders filled all 542 spans. Three broke the brief's Edit-only rule: two filled their file with a script, and one rewrote its whole file with Write. So after the pass every file is compared, text-free, with a fresh render of the same inputs in a scratch root: line count, every non-field line, field prefixes, the minor rows' text cells, and blank `Clip` and `Answer`. The rewritten file had 6 changed non-field lines; they were restored from the render with the grades kept, and all 20 files then matched. The consistency reviewer of row 64 reads 96 spans: the outliers of kinds with a usual severity, the `meaning` side of `dropped_words` plus 10 `minor` ones for calibration, and every `homophone` and `other`. | Phase 4, task 6.1 (agent, 2026-11-27) |
| 67 | Gate M4 answering (task 6.3). The answer `default` accepts the span's `Default` and records it as reviewed: the verdict takes the default's labels with `source: user`, while a blank answer stays `source: agent_default` (`test_default_answer_is_the_users`, `test_answer_forms`). The user's answers were rewritten into the grammar at the user's request: `(labels)` to `labels`, a note after labels or `default` moved to `answer-notes.md` in the run folder, `unknown` to `unsure`. Clip files are named `<recording_id>_<seg>_<span>.wav`, since editors read a trailing `:N:M` as a line and column and could not open the clips (`test_clips_ranges_padding_and_format`). | Gate M4 (user, 2026-11-28; clip names agent) |
| 68 | Gate M4 closes without the heavy local suites (`make compose-smoke`, `make test-e2e`, `make fresh-run`, `make walkthrough`) and without a second `make pre-pr` after `e600268`: Milestone 4 changes no service, endpoint or UI, and the compare unit tests, ruff, pyright and light CI cover the `default` and clip-name change. CI's heavy jobs still run at the spec branch's merge into `main`. | Gate M4 (user, 2026-11-28) |
| 69 | Copilot round 1 on PR 28, all fixed: `metrics.json` must name the run, list only distinct sample recordings (they become file names) and distinct model keys (`test_metrics_for_another_run_refused`, `test_included_ids_must_be_sample_recordings`, `test_unusable_model_list_refused`); a skipped graded file needs a usable stored key entry (`test_skipped_graded_file_needs_its_stored_key_entry`); a file that no longer parses, or holds a filled field line anywhere, counts as having entries (`test_unparseable_or_hidden_entries_protect_the_file`); a duplicated label is refused (`test_duplicate_label_refused`); `apply-review` requires the key to map exactly the file's labels onto the run's models (`test_key_from_before_a_model_was_added_refused`, `test_file_that_lost_a_label_column_refused`) and names every failing span of a file (`test_two_bad_answers_in_one_file_both_reported`, `test_collecting_parser_names_every_failing_span`); `clips` and the atomic writer keep CRLF line endings (`test_crlf_line_endings_survive_a_link`). Round 2: a model list is type-checked before it is hashed (`test_unusable_model_list_refused`); a span that starts at or past the audio's end gets no clip even when its padding reaches the audio (`test_span_past_the_audio_end_writes_no_clip_and_no_link`); a graded minor row protects its file wherever it sits (`test_minor_only_file_with_a_deleted_heading_or_separator_is_protected`). The real run's verdicts are unchanged under the new checks. | PR 28 (agent, 2026-11-28) |
| 70 | Copilot round 2's stale-input finding is fixed in Phase 4, before the merge (task 6.6): `key.json` stores a fingerprint per reviewed span and `clips` keeps an index of what each clip was cut from, and both are checked before grades, answers or clips are kept. A new agent session does the fix on `phase/compare-transcription-models/4`. No further Copilot review is requested on PR 28 before the merge; it merges on CI green when the user says so. | Gate M4 (user, 2026-11-28) |
| 71 | Task 6.6 as in D10 "File formats" (input fingerprints, clips index). A fingerprint hashes the nine rendered fields as canonical JSON, a missing field as null, so a change to `norm` or `columns` keeps a graded file (`test_span_fingerprint_covers_the_rendered_fields_only`, `test_a_change_outside_the_rendered_fields_keeps_the_graded_file`); a span added, removed, or with new text, bounds, class, tags or context refuses a skipped graded file (`test_changed_spans_refuse_when_a_graded_file_is_skipped`) and fails `apply-review`, every span named (`test_changed_span_refused`, `test_every_changed_span_is_named`). Legacy: a schema-1 key, or a recording without inputs, is kept as it is and not adopted, and `apply-review` counts it in its summary (`test_legacy_key_is_kept_unchecked_and_not_adopted`, `test_legacy_key_applies_unchecked_and_says_so`, `test_legacy_key_gives_the_same_verdicts`). Readers (lens 11): `schema_version` must be the integer 1 or 2, not a bool; schema-2 `inputs` must be an object; a recording entry that is not an object, a fingerprint that is not 64 lowercase hex, null or a number, an unknown or a missing span each refuse (`test_unusable_stored_inputs_refuse_a_graded_file`, `test_unusable_inputs_refused`); unusable inputs with no graded file are simply rewritten (`test_unusable_inputs_without_a_graded_file_are_replaced`). Clips: `first` and `last` are the padded range before the clamp, so reuse is decided without decoding and a new padding cuts every clip again (`test_index_records_what_each_clip_was_cut_from`, `test_a_changed_span_gets_its_clip_cut_again`, `test_a_new_padding_cuts_every_clip_again`); a clip without a matching entry, run `01a20aec`'s 84 included, is cut again when next selected, with no new summary count (`test_a_clip_without_a_matching_entry_is_cut_again`); an unusable index or entry, NaN, infinite or bool bounds included, is no match (`test_unusable_index_or_entry_cuts_again`, `test_bool_bounds_do_not_match`); other entries and clips stay as stored (`test_entries_and_clips_of_unselected_spans_are_never_touched`); a stale clip of a span now past the audio's end is deleted and only fresh clips are linked (`test_a_span_moved_past_the_audio_end_loses_its_stale_clip`, `test_a_stale_clip_is_not_linked_before_it_is_cut_again`); a selected span's bounds must be finite numbers no larger than 1e7 s (`test_unusable_span_bound_refused_before_any_write`, a 400-digit integer and 1e308 included), and a lone surrogate in a text hashes without a crash (`test_span_fingerprint_covers_the_rendered_fields_only`). After the code review, `clips` refuses a review file whose spans changed, so no new clip sits under a section's old text and range (`test_a_review_file_whose_spans_changed_is_refused`, `test_an_unusable_key_is_refused`, `test_no_fingerprints_to_check_cuts_as_before`); an out-of-range span's own link is cleared with its stale clip (`test_a_span_moved_past_the_audio_end_loses_its_stale_clip`); `review-files` says when a stored entry is malformed or the key's schema is unknown, not that the spans changed. A recording carried forward without inputs stays unchecked by design: nothing records what was graded, and the summary counts it. On run `01a20aec` `apply-review` gave 542 spans, 542 resolved, "20 recordings without input fingerprints", and `verdicts.jsonl` byte-identical. | Phase 4, task 6.6 (agent, 2026-11-28) |
| 72 | Generated file names hold no reserved character: `review.safe_file_stem` replaces the characters in `RESERVED_NAME_CHARS` (`:`, `*`, `?`, `"`, `<`, `>`, the vertical bar, `\`, `/`), whitespace and control characters with `_`, and `clip_name` uses it, so a clip opens in editors, shells and on every OS (`test_clip_name_replaces_reserved_and_control_characters`, `test_clip_name_keeps_ordinary_ids`). Existing clip names do not change. | process retro round 6 F1 (user, 2026-12-03) |
| 73 | `vi compare tag`: the validator's duplicate-name check gets the current names of the categories created at or before the reviewed suggestion's `created_at`, active or not. Production passed every name at tag time; a category a later `accept_new` review created would otherwise reject the very proposal its target expects. Renames since the suggestion are the remaining drift (`test_validator_names_as_of_the_suggestion`). | Phase 5 start (user, 2026-12-05) |
| 74 | `vi compare tag` writes `tags.jsonl` (one line per model, recording and repeat) and a text-free `tags-summary.json`: per recording the eligibility or skip reason, target, action, method and majority labels; per model the pair and repeat counts, token totals and the D16 figures; and the noise floor. The report (8.1) reads the summary and does not recompute it. Both files are written whole at the end (`test_summary_figures`, `test_interrupted_run_keeps_earlier_files`). | Phase 5 start (user, 2026-12-05) |
| 75 | `vi compare tag --dry-run` prints eligible recordings, skips by reason and the planned call count, builds no chat model and writes nothing, so task 7.4 can check the real run's input hashes before spending (`test_dry_run_counts_calls_and_writes_nothing`, `test_dry_run_without_api_key`). | Phase 5 start (user, 2026-12-05) |
| 76 | Spec scenarios added by `test-planning` for Phase 5 (spec `downstream-signals`): an assigned review with `undone_at` set is `no_review`, as `vi compare sample` reads it (`test_undone_assigned_review_is_no_review`); a pair not `done` or without a usable hypothesis is `no_hypothesis`, exit 1 (`test_pairs_without_usable_hypothesis`); an unreadable baseline JSON or snapshot is `input_mismatch` (`test_unreadable_baseline_transcript_json_is_input_mismatch`, `test_malformed_category_snapshot_is_input_mismatch`); `llm_auth_failed` and `schema_version_changed` refuse with exit 2 and write nothing (`test_credentials_rejected`, `test_schema_version_changed`); a repeat that ends in `llm_unavailable` or `invalid_output` is a line with no label, exit 1 (`test_failed_repeats_recorded`); the majority needs more than half of the requested repeats (superseded by row 78: the majority of the successful repeats, `test_majority_over_successful_repeats`), and one repeat leaves the repeat disagreement null (`test_single_repeat_noise_floor_null`); the confidence given to the target is 0 when the model lists it nowhere (`test_confidence_to_target_is_zero_when_the_model_lists_it_nowhere`), and `accept_new` targets are left out of that mean (`test_accept_new_targets_are_left_out_of_the_confidence_mean`). Signals: transcripts count as `done`, `superseded` or `failed` (`test_two_model_versions_make_two_groups`); a suggestion and its reviews count with the transcript it was made from (`test_retranscribed_recording_counts_with_its_suggestion`); null `rtf` rows are left out of the RTF figures (`test_null_rtf_rows`); null `model_name` rows are counted outside the groups (`test_null_model_name_outside_groups`). Tagging calls run one after another (`test_calls_run_one_after_another`). | Phase 5 start (agent, 2026-12-05) |
| 77 | Code-review findings on PR 33, fixed: any other provider error fails only its repeat, as `provider_error` (`test_provider_error_fails_only_that_repeat`); a pair whose repeats all failed has the label `failed` and is left out of the figures and the noise floor, so an outage is not read as disagreement (`test_pair_with_every_repeat_failed_is_left_out_of_the_figures`); an unexpected error exits 2 and says nothing was written (`test_unexpected_error_exits_2_and_writes_nothing`); the two output files are replaced together, the earlier ones restored if the second rename fails (`test_second_rename_failure_keeps_the_earlier_files`, `test_second_rename_failure_on_a_first_run_leaves_neither_file`); the dry run refuses a provider the chat-model factory does not support, read from the public `init_chat_model`'s "Unsupported" refusal (`test_dry_run_refuses_an_unknown_provider`, `test_provider_check_reads_what_the_factory_says`); the baseline's copy in `hyp/` must hold the production transcript's text, else `input_mismatch` (`test_baseline_copy_differing_from_production_is_input_mismatch`); each figure block names its recording count, and `differs_from_baseline` is null when nothing was compared (`test_figures_name_their_recording_count`, `test_a_method_without_recordings_has_null_rates`). The interface parts (`provider_error`, exit 2, the `failed` label, null `differs_from_baseline`) were confirmed by the user in row 78. | Phase 5 code review (agent, 2026-12-05) |
| 78 | Review round 2 on PR 33. The user kept row 77's interface changes and decided: two `provider_error` calls in a row stop the run with `provider_failing`, exit 2, nothing written, so a dead account cannot replace earlier results (`test_two_provider_errors_in_a_row_stop_the_run`, `test_a_success_resets_the_provider_error_count`); a pair's label is the majority over its successful repeats, `failed` when none succeeded, and each pair records its failed repeats (`test_majority_over_successful_repeats`, `test_failed_repeats_are_counted_per_pair_and_a_lone_success_decides`); a missing or differing baseline copy in `hyp/` is the skip reason `baseline_copy_mismatch` (`test_baseline_copy_differing_from_production_is_baseline_copy_mismatch`, `test_baseline_without_a_hypothesis_file_is_baseline_copy_mismatch`). Agent fixes in the same round: `provider_error` covers only `langchain_core` `ModelError`s and exceptions carrying an HTTP status, and any other exception ends the run as a code fault, exit 2 (`test_a_code_error_is_not_a_provider_error`, `test_an_exception_with_an_http_status_is_a_provider_error`); every classifier version's provider is checked before the first paid call (`test_unsupported_provider_on_a_later_version_refuses_before_any_call`); the dry run's provider check treats any `ValueError` but a pydantic `ValidationError`, an `ImportError` and a blank provider as unsupported (`test_provider_check_reads_what_the_factory_says`, `test_a_blank_provider_is_unsupported`); a failing restore still restores the rest (`test_a_failing_restore_still_restores_the_rest`). Accepted: a `provider_error` repeat records 0 tokens for calls made before it, since `Classifier.run` attaches spent tokens only to `LlmAuthError` and `LlmUnavailable` and D16 makes no change to `voiceintake.tagging`; the token totals of `tags-summary.json` can under-count by those calls. | Phase 5 review round 2 (user, 2026-12-05) |
| 79 | Review round 3 on PR 33. The user decided that a call ending in `llm_unavailable` counts towards the two-in-a-row stop like `provider_error`, so a full outage stops the run with `provider_failing` and keeps the earlier files; `invalid_output` and a success reset the count (`test_two_unavailable_calls_in_a_row_stop_the_run`, `test_a_success_resets_the_provider_error_count`). Agent fixes: a restore that fails keeps its aside file in the run folder, so the earlier content is never deleted (`test_a_failing_restore_still_restores_the_rest`); `tag` reads an exception's HTTP status with its own helper instead of a private one of `voiceintake.tagging`. Accepted: the dry run's provider check counts any non-pydantic `ValueError` from `init_chat_model` as unsupported; `anthropic` is the provider in use, and the real run checks every provider before its first call. The user then ended the local review loop: no fourth round, Copilot reviews at the gate. | Phase 5 review round 3 (user, 2026-12-05) |
| 80 | Gate M5 review. GitHub's update-branch onto `e090bd8` rewrote the phase commits, so no `code-review` record covered PR 33's head and `pr-copilot.sh` refused; the round-3 fixes had not been reviewed locally either. The user chose one more `code-review` of PR 33 with the severity rule (round 1 on the new counter): important findings are fixed, nits are noted, and the PR is then marked ready for Copilot round 1. | Gate M5 (user, 2026-12-06) |
| 81 | Gate M5 review of PR 33. The `provider_failing` stop of rows 78 and 79 counts pairs, not calls: two pairs in a row whose every repeat ended in `provider_error` or `llm_unavailable` stop the run, and a pair with a success or an `invalid_output` resets the count. One excerpt the provider always refuses (a 400, a refusal) is then labelled `failed` and the run goes on; with the call count its own repeats stopped the run, and every rerun at the same place. A dead account stops after six calls with `--repeats 3` (`test_two_failed_pairs_in_a_row_stop_the_run`, `test_unavailable_pairs_count_towards_the_stop`, `test_one_excerpt_the_provider_always_refuses_does_not_stop_the_run`). The user left this to the agent: it affects only `vi compare tag`, not the tagging pipeline. Same review: a restore that fails after a failed write raises `OutputsNotRestored`, and the command names the files that hold the new run's content and the kept earlier copy instead of saying that nothing was written (`test_a_failed_restore_is_reported_with_the_kept_copy`, `test_a_failed_removal_on_a_first_run_is_reported`). Nits noted, not fixed: un-fsynced aside copies, `signals`' unexpected-error exit code, the review fields dropped on a `baseline_copy_mismatch` skip, and `signals` not checking `sample.json`'s run id. | Gate M5 (agent, 2026-12-06) |
| 82 | UAT M5 answers. The tag-agreement figures are plausible but not a strong signal: the model choice rests on the first stage, the transcription evaluation and the user's review (D11 already makes tag agreement information only); the report keeps the tag section short. The `small.en` group in `signals.json` (the first model at setup, soon replaced) is left out of the report; it stays in the database (*superseded by row 86: the report shows every group*). The Parakeet figures match the user's experience. Phase 6 adds a short account, in past tense, of how the transcription model was chosen, in `docs/` (task 9.1's `docs/evaluations/transcription/`). | UAT M5 (user, 2026-12-06) |
| 83 | Gate M5 check of the row 81 fixes, and the review loop on `tag.py`'s failure handling (important findings in five reviews running). The user chose the simpler write: `tags.jsonl` first, then `tags-summary.json`, each written whole with a rename, and the summary holds `tags_sha256`, the sha256 of its `tags.jsonl` (`schema_version` 2). The copy-aside and restore code and `OutputsNotRestored` are gone. A refusal or stop writes neither file; an unexpected error leaves the summary as it was and says so, and a `tags.jsonl` written before it no longer matches the summary, which a reader refuses (`test_the_summary_holds_the_sha256_of_tags`, `test_a_failed_summary_write_leaves_a_summary_that_does_not_match`, `test_a_failed_summary_write_on_a_first_run_leaves_no_summary`, `test_a_failed_summary_write_is_reported`; user, 2026-12-06). Agent fix in the same check: the `provider_failing` stop counts recordings, not pairs: two recordings in a row whose every call, for every model, failed at the provider stop the run, since a recording whose content the provider refuses fails for every model alike (`test_two_failed_recordings_in_a_row_stop_the_run`, `test_unavailable_recordings_count_towards_the_stop`, `test_one_recording_refused_for_every_model_does_not_stop_the_run`). A dead account stops after two recordings (36 calls with 6 models and 3 repeats). The real run's summary (2026-12-06) is schema 1, without `tags_sha256`; the report reads it unchecked with a note. | Gate M5 (user and agent, 2026-12-06) |
| 84 | Gate M5 review round 3 (the cap; the user approved a fourth review of the fix, 2026-12-07). A run with fewer recordings than the two-in-a-row stop needs (one eligible recording) also stops with `provider_failing` when every call of the run failed at the provider, so a dead account never replaces earlier results (`test_a_run_whose_every_call_failed_stops_with_one_recording`). Nits fixed in the same commit: both texts are built before the first rename; `write_text_atomic` writes the text's bytes as they are (`newline=""`), so `tags_sha256` matches the file on every platform; a dry run's summary has no `tags_sha256`; the per-recording reset is pinned with three recordings (`test_a_recording_between_failed_ones_resets_the_count`). The report (task 8.1) shows a note instead of the tag figures when a schema 2 summary's `tags_sha256` does not match `tags.jsonl`, and shows a schema 1 summary with an unchecked note (`comparison-evaluation`, "Tag summary out of date"). Accepted: no directory fsync after the renames (a power cut can lose a completed run's files, which the hash then shows; the run is repeatable), and `write_text_atomic` stays apart from `review._write_text_atomic`. | Gate M5 (user and agent, 2026-12-07) |
| 85 | Copilot round 1 on PR 33. A model key from `run.json` becomes a folder under `hyp/`, and `tag` sends what it reads there to the provider, so `tag` refuses a key that is not a plain folder name (`manifest_invalid`, exit 2, before any call: `test_a_model_key_that_is_not_a_folder_name_is_refused`) and does not read a hypothesis whose resolved path leaves the run's `hyp/` (a linked folder: the pair counts as `no_hypothesis`, `test_a_hypothesis_folder_linked_outside_the_run_is_not_read`). Telemetry as built: the `vi compare` commands set up no exporter, so `tag`'s calls export no `tagging.*` spans or `vi.tagging.repairs`, and production counts are unaffected; the spec, D16 note, risk line, task 7.1 and runbook said the opposite and now match the code (keeping it so leaves no comparison signal in the production metrics). `differs_from_baseline` counts two `split` labels as a difference, like the agreement rate counts `split` as a disagreement: `split` means no label (`test_two_split_labels_count_as_a_difference`). No exporter: `test_no_telemetry_exporter_is_set_up`. Round 5 (the fix's review) added a NUL byte to the refused keys and reads the checked path itself. Round-4 nits fixed in the same commit (`test_both_texts_are_built_before_the_first_rename`, the one-recording stop test with both earlier files and the CLI, docstring and doc wording). | Copilot round 1 (agent, 2026-12-07) |
| 86 | Phase 6 start, the report's open points. **Signals:** the report shows every `signals.json` group, `small.en` included, with nothing filtered; this replaces row 82's "left out" (the user's UAT answer allowed ignoring it; asked again, "just show it"). **Excerpts:** `report.md` (never committed) is the aggregate plus an appendix of the spans that decided it: every resolved `meaning` span where the recommended model, or the best candidate when the baseline is recommended, and the baseline differ in correctness, with the span id, each model's text and the correct text. **Inputs:** a missing, unreadable or inconsistent core input (`metrics.json`, `spans.jsonl`, `verdicts.jsonl`: another run, a verdict for a span that is not a graded span, a model not in the run, span counts that differ from `metrics.json`) exits 2, names the file and the command to run again, and writes nothing (*a run with no graded spans needs no `verdicts.jsonl`: row 91*); graded spans without verdicts exit 2 listing their recordings (spec); any problem with `tags-summary.json` or `signals.json` is a note in its section and the report is still written. `report` writes only `report.md`, `--aggregate-only` only `report-aggregate.md`, each whole. **Real run:** task 8.3 runs on run `01a20aec` when the code is ready, in a one-shot `compare` container (no database, no network). | Phase 6 start (user, 2026-12-07) |
| 87 | The model-key check of row 85 moves from `tag` into `evaluate._models`, which `metrics` and `tag` both use, so `metrics` also refuses a `run.json` key that is not a plain folder name (`manifest_invalid`, exit 2, before any `hyp/` read: `test_a_model_key_that_is_not_a_folder_name_is_refused_by_metrics`; `tag`'s `test_a_model_key_that_is_not_a_folder_name_is_refused` unchanged). `review-files`, `clips`, `apply-review` and `report` take the model list from `metrics.json`, which only a checked `metrics` writes. | Phase 6 start, HANDOFF gap (agent, 2026-12-07) |
| 88 | `vi compare report` as built (tasks 8.1, 8.2; rows 86, 87). Refusal codes: `spans_missing` for `metrics.json` and `spans.jsonl` (another run, a field missing, null where the producer writes none, a bool, NaN or infinite, a duplicate span, counts that differ: `test_a_damaged_metrics_or_spans_file_is_refused_and_nothing_is_written`), `verdicts_invalid` for `verdicts.jsonl` (unreadable, a span that is not graded or not in `spans.jsonl`, another recording or class, a duplicate, a model not in the run, an unknown status, severity or source: `test_a_verdict_that_disagrees_with_the_spans_is_refused_and_nothing_is_written`, `test_a_verdict_for_an_unknown_span_is_refused`), `review_incomplete` for graded spans without a verdict, a missing `verdicts.jsonl` included (`test_graded_spans_without_a_verdict_are_refused_listing_the_recordings`, `test_a_missing_verdicts_file_with_graded_spans_is_refused_as_incomplete`); no message holds text (`test_no_message_of_any_refusal_holds_transcript_text`). Rule: rates rounded half-up at one decimal from the float's repr (`test_rounding_to_one_decimal_is_half_up`), a model without words ranks last and one without an RTF after those with one (`test_a_model_without_words_ranks_last`, `test_a_model_without_a_real_time_factor_ranks_after_one_with`), each spec tie-break pinned (`test_tie_*`). Bootstrap: one draw matrix for every model from `numpy.random.default_rng` seeded with the first 8 bytes of sha256(run id); percentiles 2.5 and 97.5; a resample with no words is left out (`test_bootstrap_intervals_are_the_same_for_the_same_run_id`, `test_another_run_id_draws_other_resamples`, `test_a_resample_with_no_words_has_no_rate_and_no_interval`). A contested span is a resolved graded span with a non-empty `contested_for`, one denominator for every model (`test_contested_win_rate_uses_resolved_contested_spans_for_every_model`); overridden means the final correct models differ from the agent grade as sets (`test_counts_show_auto_resolved_overridden_unresolved_and_agreement`) (*counted over the verdicts the user answered since row 90*). Tag noise: strictly less than the baseline's repeat disagreement, both compared at nine decimals so that 0.95 − 0.85 equals a 0.1 floor (found on the real run: `test_a_difference_equal_to_the_noise_floor_is_not_within_noise`, `test_a_difference_equal_to_the_floor_after_float_subtraction_is_not_within_noise`); the runtime table says peak memory is the process's high-water mark (pre-existing in `run`, backlog); every signals group shown (`test_every_signals_group_is_shown_with_null_rates_as_n_a_and_pipes_escaped`); tag and signals problems are notes (`test_a_tag_summary_problem_gives_a_note_and_the_report_is_still_written`, `test_a_signals_problem_gives_a_note_and_the_report_is_still_written`). VAD totals over the included recordings, a malformed entry counted as no count (`test_a_malformed_vad_record_counts_as_no_count_not_a_refusal`). `char_run_distribution` and `pathology_locations` are diagnostics and not shown. The appendix fences each text with a fence it cannot close (`test_the_correct_text_is_fenced_with_a_fence_the_text_cannot_close`); the aggregate has no text and writes only itself (`test_the_aggregate_has_no_appendix_and_no_text_and_writes_only_itself`). | Phase 6, tasks 8.1 and 8.2 (agent, 2026-12-07) |
| 89 | Final security review of the whole change (task 9.2): the committed UAT files `questions/uat-m2.md` and `questions/uat-m3.md` quote transcript text (the M3 span table, words in the M2 answers). The user kept them as they are: the repository is private and they are the user's own notes; they reach `main` with the squash and the archive. Recorded as accepted in `reviews/2026-12-07-security-review-e3e2f21.md`. | Gate M6 (user, 2026-12-08) |
| 90 | Code review round 1 of PR 35, fixed. Every compare reader of a file that may hold text splits lines on `\n` only (`manifest.jsonl_lines`, `text_lines`), since `json.dumps(ensure_ascii=False)` writes U+2028, U+2029 and U+0085 raw and `splitlines` cut such a record, so a valid run was refused for good: `report`, `review-files`, `clips` and `apply-review` (`test_a_line_separator_in_a_span_or_a_verdict_text_does_not_split_the_record`, `test_review_files_reads_a_span_whose_text_holds_a_line_separator`, `test_a_span_text_holding_a_line_separator_does_not_split_its_record`, `test_a_line_separator_in_a_span_text_or_a_none_answer_keeps_the_record_whole`). (*superseded by row 91*) `report` reads `key.json` and, for a recording with input fingerprints, refuses verdicts whose spans changed since the review (`verdicts_invalid`, each span named; `key_invalid` for a missing or unusable key), and reads a recording without fingerprints unchecked with a count in the header, as `apply-review` does (row 71; run `01a20aec` is schema 1) (`test_verdicts_of_spans_that_changed_since_the_review_are_refused_and_nothing_is_written`, `test_a_schema_1_key_is_read_unchecked_and_the_report_says_so_with_the_count`, `test_a_missing_or_unusable_key_is_refused_as_key_invalid_and_nothing_is_written`). Nits fixed: the agreement rate and the overridden count are over the verdicts the user answered, with agent defaults counted apart (`test_counts_show_auto_resolved_overridden_unresolved_and_agreement`); a missing `verdicts.jsonl` lists the recordings (`test_a_missing_verdicts_file_with_graded_spans_is_refused_as_incomplete`); a baseline-only run has no appendix (`test_a_run_with_only_the_baseline_writes_the_report_without_an_appendix`); only `aligned.TAGS` are printed (`test_the_tag_table_prints_the_known_tags_only`). | Gate M6 code review (agent, 2026-12-08) |
| 91 | Code review round 2 of PR 35 found two more important holes in row 90's `key.json` check (in the same component two rounds running): `review-files --force` rewrites `key.json` to match new spans while old verdicts stay, and a run with nothing to review was refused for a missing `key.json`. The user chose the simpler design (round 8, option (a)): `apply-review` writes each verdict's `span_sha256`, the fingerprint of the span it judged; `report` compares it with the span in `spans.jsonl`, refuses a mismatch with `verdicts_invalid` (advice: `review-files --force`, answer again, `apply-review`), reads a verdict without it unchecked and counts those recordings, and no longer reads `key.json`. `apply-review` is not re-run on run `01a20aec` (its report says its verdicts are unchecked) (`test_each_verdict_carries_the_fingerprint_of_its_span`, `test_a_changed_span_is_refused_even_when_a_regenerated_key_json_matches_it`, `test_a_changed_span_gets_the_review_files_advice_before_the_consistency_and_completeness_checks`, `test_a_malformed_span_sha256_is_refused`, `test_legacy_verdicts_without_span_sha256_are_read_unchecked_and_the_report_says_so_with_the_count`, `test_a_recording_with_no_graded_spans_is_not_counted_unchecked`, `test_a_run_with_no_graded_spans_writes_the_report_without_key_json_or_verdicts`). Round 2 nits in the same commit: `manifest.text_lines` also splits after a lone CR, so a CR-only review file keeps its clip links (`test_set_clips_links_the_clips_of_a_file_saved_with_cr_only_endings`); the records name the report's inputs; row 88's overridden clause and row 90's `key.json` check are marked; the README's Whisper sentence matches the report. | Round 8 (user, 2026-12-09) |
| 92 | Code review round 3 of PR 35 (the cap) found two important edge cases in row 91's check; the user chose to fix both with tests and no fourth local round (Copilot reviews the PR when it is marked ready), the four nits recorded as known limits in the round 3 record. `apply-review` writes `span_sha256` only for a recording whose inputs it checked against `key.json`; a recording applied unchecked (a schema-1 key, a recording without inputs) gets none, so `report` counts it unchecked (`test_legacy_key_gives_the_same_verdicts_without_a_span_fingerprint`, `test_a_recording_without_inputs_gets_no_span_fingerprint`). A verdict whose `span_id` is not a string is refused with `verdicts_invalid`, not a crash (`test_a_verdict_id_that_is_not_a_string_is_refused_not_a_crash`). | Review cap (user, 2026-12-11) |
| 93 | UAT M6 answers. The user accepts the report on run `01a20aec` and its recommendation, `fluid-speech-pro`, and chose option (a): propose the adoption change for `fluid-speech-pro` (`/opsx:propose`) after this change is archived and merged into `main`. The hand-over note (`HANDOFF.md`) is written for that change. | UAT M6 (user, 2026-12-11) |
| 94 | Copilot round 1 on PR 35 found two defects, fixed with tests: every displayed one-decimal figure (rates, difference, interval bounds, the CLI line) is rounded half-up like the ranking, so the shown order never contradicts the recommendation (`test_a_meaning_rate_on_a_half_boundary_is_shown_half_up_everywhere`, `test_the_displayed_order_never_contradicts_the_recommendation`); a missing key is refused apart from an allowed explicit null, `spans_missing` for `metrics.json` and the section note for `tags-summary.json` and `signals.json` (`test_a_missing_nullable_metrics_field_is_refused_naming_the_file_and_field`, `test_a_missing_tag_summary_field_gives_the_note_and_the_report_is_still_written`, `test_a_missing_signals_field_gives_the_note_and_the_report_is_still_written`, `test_explicit_nulls_stay_allowed_in_the_three_inputs`). Run `01a20aec`'s aggregate is unchanged. The user chose to merge on CI green after the fix, with no further local review and no Copilot round 2; Copilot reviews the whole change on the spec→`main` PR. | Copilot round 1 (user, 2026-12-12) |

## Open Questions

Round 4, the chat decisions (rows 24 to 27), gate M1 (rows 28 to 33), gate M2 (row 41) and the pathology flags (row 42) are
settled. Two points may come back later:

- Task 4.5 reports the real span counts before review starts and reopens round-1 Q5 if the volume is too high (Risks).
- If the pinned torch and torchaudio pair ever fails, the fallback (the newest torch with torchaudio 2.11.1, which also ran in
  the spike) goes to the user before it is used (row 30).
