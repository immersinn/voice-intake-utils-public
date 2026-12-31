# transcription-comparison Specification

## Purpose
Run candidate transcription models on a sample of recordings, offline in an isolated `compare` runtime, on the production model's own cut list, and record each run in a manifest under `comparisons/<run_id>/`. Created by the change `compare-transcription-models` (archived 2026-12-12).

## Requirements
### Requirement: Comparison model set

The comparison SHALL use the baseline model's transcripts as the baseline plus at most five candidate models, so that no more than
six models take part. The registry's baseline entry SHALL record the baseline model and the pin it stands for. A transcript belongs
to the baseline when its `model_name` and `model_version` match that pin, not when only the model name matches. The baseline is
Parakeet-TDT 0.6B v3 int8 (`parakeet-tdt-0.6b-v3-int8`), the production model until `adopt-fluid-speech-pro` (2026-12-15), which
production no longer ships: its `model_name` is `nvidia/parakeet-tdt-0.6b-v3` and its `model_version` is `sha256:1495e91b59d7fc53`
(`sha256:` and the first 16 hex characters of its archive's sha256), fixed as constants in `voiceintake.compare.sample`
(`BASELINE_MODEL`, `BASELINE_VERSION`; `adopt-fluid-speech-pro` design row 6). With every reviewed transcript now made by
`fluid-speech-pro`, a new comparison finds no eligible recording until the baseline follows the production model (backlog, "A
compare baseline that follows the production model"). Each candidate SHALL be defined in the same pinned registry. Each entry SHALL record:

- a model key;
- a model family (models that share an architecture and training lineage share a family);
- the Hugging Face repository id;
- the commit revision;
- the licence;
- the runtime library and its version;
- the decoding parameters.

A candidate SHALL be permitted only if its weights can be downloaded without a non-commercial or otherwise restrictive licence and it
runs on the CPU-only host.

#### Scenario: Default candidate set

- **WHEN** `vi compare run` is invoked without `--models`
- **THEN** the candidates are the registry's default set (`parakeet-tdt-0.6b-v3-fp32`, `whisper-large-v3`, `qwen3-asr-1.7b`,
  `granite-speech-5.0-2b`, `fluid-speech-pro`)
- **AND** the baseline is `parakeet-tdt-0.6b-v3-int8`
- **AND** `parakeet-tdt-0.6b-v3-int8`, `parakeet-tdt-0.6b-v3-fp32` and `fluid-speech-pro` are in the `parakeet` family

#### Scenario: Too many models

- **WHEN** `vi compare run --models` names six candidates
- **THEN** the command exits 2 with a message that at most five candidates are allowed besides the baseline
- **AND** nothing is written

#### Scenario: Unknown model key

- **WHEN** `--models` names a key that is not in the registry
- **THEN** the command exits 2 and lists the valid keys

### Requirement: Baseline is not re-transcribed

The comparison SHALL use the existing baseline transcripts in `transcriptions/` as the baseline hypothesis and SHALL NOT run the
baseline model again. The fp32 Parakeet candidate is a separate model
with its own pinned weights in the `compare-model-cache` volume. The comparison SHALL NOT modify `transcriptions/`, `raw-data/`,
the database or the production worker image.

#### Scenario: Baseline read from the transcript files

- **WHEN** a run starts
- **THEN** the baseline for each recording is read from `transcriptions/<recording_id>.json`
- **AND** the transcript's `engine`, `model_name` and `model_version` are copied into the run manifest

#### Scenario: Same model name, other version

- **WHEN** a transcript has the baseline's `model_name` but a `model_version` that differs from the pin
- **THEN** it does not belong to the baseline and is counted as made by another production model

#### Scenario: Superseded transcripts are ignored

- **WHEN** `transcriptions/_superseded/` contains an earlier transcript of a recording
- **THEN** it is not used as a baseline or as a candidate

#### Scenario: Inputs are mounted read-only

- **WHEN** the `compare` service runs
- **THEN** `raw-data/` and `transcriptions/` are mounted read-only
- **AND** the only writable data path is `comparisons/`

### Requirement: Recording population

A recording SHALL qualify when it has an audio file in `raw-data/` and a `done` transcript in `transcriptions/` made by the
baseline model. Recordings transcribed by another production model SHALL be left out and counted in `sample.json`.

A run SHALL take a sample of at most `--limit` qualifying recordings (default 20), chosen as follows:

- First, qualifying recordings that are not discarded and whose current assignment comes from a review of a suggestion made from
  their baseline transcript, so that tag agreement covers the whole sample (spec `downstream-signals`).
- Then, if there are fewer than `--limit` of those, other qualifying recordings, with discarded ones (`discarded_at` set) last.
- Within each group, a pseudo-random order seeded from the run id.

`vi compare sample [--limit N] [--recording ID]…` SHALL draw the sample. It runs in the `cli` service, because the review state
is in the database. It SHALL read only inside read-only transactions and write only under `comparisons/<run_id>/`. It SHALL
create the run id (UUIDv7) and write `comparisons/<run_id>/sample.json`, which holds no text. The file records:

- the recording ids and audio hashes;
- the qualifying count, and the count left out for another production model;
- the groups and the seed of the draw.

`vi compare run` copies these into `run.json`. `--recording ID` (repeatable) SHALL replace the sample with the named recordings. `vi compare run <run_id>`
then transcribes that sample in the `compare` service. The draw SHALL be reproducible from the run id and the database state.

#### Scenario: Fewer qualifying recordings than the limit

- **WHEN** 16 recordings qualify and `--limit` is 20
- **THEN** the run includes all 16
- **AND** the manifest lists each one with its audio sha256 and duration

#### Scenario: Reviewed recordings first

- **WHEN** 60 recordings qualify, 45 of them reviewed and not discarded
- **THEN** the run includes 20 of the 45 reviewed recordings
- **AND** `sample.json` records how many qualified and how the sample was drawn

#### Scenario: Same sample from the same run id

- **WHEN** the sample is drawn twice with the same run id and the same database state
- **THEN** both draws give the same recordings

#### Scenario: Recording without a baseline

- **WHEN** `--recording ID` names a recording that has no `done` transcript from the baseline model
- **THEN** the command exits 2 with `no baseline transcript`

#### Scenario: Recordings from another production model

- **WHEN** some recordings were transcribed by a production model other than the baseline
- **THEN** they are left out of the sample and `sample.json` counts them

### Requirement: Shared cut list

Every candidate SHALL transcribe the same audio segments as the baseline. The cut list SHALL be the baseline transcript's segment
boundaries (`start`, `end`). Each candidate SHALL transcribe every cut independently, with no text carried from earlier cuts, and its
output SHALL be stored per cut. This keeps the hypotheses aligned segment by segment.

#### Scenario: Candidate output is aligned to baseline segments

- **WHEN** a candidate transcribes a recording whose baseline has 42 segments
- **THEN** its output has exactly 42 segments with the same `start` and `end`
- **AND** a cut where the candidate produced no text is stored as an empty segment, not dropped

#### Scenario: Baseline segment longer than a model's window

- **WHEN** a baseline segment is longer than a candidate's maximum input length
- **THEN** the run fails for that recording and model with `cut_too_long`
- **AND** the failure is recorded in the manifest and other recordings continue

### Requirement: Candidate transcription run

`vi compare run <run_id>` SHALL write each candidate's output to `comparisons/<run_id>/hyp/<model_key>/<recording_id>.json`. The output
SHALL use the production transcript JSON schema extended with per-segment `avg_logprob` and `no_speech_prob`, which are null when the
model does not expose them. Decoding SHALL be deterministic: temperature 0, a fixed beam size and no prompt or biasing. For each
recording and model the run SHALL record processing time, real-time factor and peak memory as information only.

The LLM decoders (Qwen3-ASR and Granite) SHALL stop at 256 new tokens per cut. A cut that reaches the cap SHALL keep the text
generated so far and SHALL be recorded as truncated in the manifest.

The unit of work SHALL be one `(model, recording)` pair. Each pair's output file SHALL be written to a temporary file and renamed
into place, and the pair SHALL be marked `done` in the manifest right after, so an interruption loses at most the pair in progress.
`--resume` SHALL skip a pair only when it is `done` and its output file exists and parses, and SHALL run every other pair again.
`run` without `--resume` on a run that already has pair statuses SHALL exit 2 with `run_already_started` and change nothing.

#### Scenario: Successful run

- **WHEN** `vi compare run` completes for all recordings and models
- **THEN** every `(model, recording)` pair has an output file and a `done` entry in `comparisons/<run_id>/run.json`
- **AND** the command exits 0

#### Scenario: One model fails on one recording

- **WHEN** a candidate raises an error on a recording
- **THEN** that pair is recorded as `failed` with an error code and message
- **AND** the remaining pairs still run
- **AND** the command exits 1

#### Scenario: Resume an interrupted run

- **WHEN** `vi compare run <run_id> --resume` is invoked after an interruption
- **THEN** pairs that are already `done` with unchanged model revision, decoding parameters and library versions are skipped
- **AND** the remaining pairs are transcribed into the same run

#### Scenario: Interrupted in the middle of a pair

- **WHEN** a run is killed while a model is transcribing a recording, after 7 of that model's 20 recordings are `done`
- **THEN** `hyp/<model_key>/` holds exactly the 7 finished output files and no partial file
- **AND** `--resume` transcribes the other 13 recordings for that model and none of the 7 again

#### Scenario: A done pair whose output is missing

- **WHEN** `--resume` finds a pair marked `done` whose output file is missing or does not parse
- **THEN** that pair is transcribed again

#### Scenario: A failed pair on resume

- **WHEN** `--resume` finds a pair marked `failed`
- **THEN** that pair is transcribed again
- **AND** its new status replaces the failure in the manifest

#### Scenario: Run repeated without resume

- **WHEN** `vi compare run <run_id>` is invoked without `--resume` on a run that already has pair statuses
- **THEN** the command exits 2 with `run_already_started`
- **AND** no output file or manifest entry changes

#### Scenario: Resume with changed parameters

- **WHEN** `--resume` is used but a model's revision, decoding parameters or library versions differ from the manifest
- **THEN** the command exits 2 with `run_params_changed` and starts nothing

#### Scenario: An LLM decoder reaches the token cap

- **WHEN** Qwen3-ASR or Granite generates 256 new tokens for a cut without ending
- **THEN** the cut keeps the text generated so far
- **AND** the manifest records that cut as truncated for that model and recording

#### Scenario: A cut ends before the cap

- **WHEN** an LLM decoder ends a cut before 256 new tokens
- **THEN** the cut is not recorded as truncated

### Requirement: Offline execution after model download

`vi compare fetch-models` SHALL download each selected model's pinned revision into the `compare-model-cache` volume and verify it
against the registry. `vi compare run` SHALL run with Hugging Face offline mode enabled and SHALL make no network calls.

#### Scenario: Fetch then run offline

- **WHEN** `vi compare fetch-models` has completed and the run starts with no network
- **THEN** the run completes using only cached weights

#### Scenario: Model not fetched

- **WHEN** `vi compare run` needs a model that is not in the cache
- **THEN** the command exits 2 with `model_not_cached` and names `vi compare fetch-models`

#### Scenario: Revision mismatch

- **WHEN** the cached snapshot's revision differs from the registry's pinned revision
- **THEN** `fetch-models` downloads the pinned revision
- **AND** `run` refuses the mismatched snapshot with `model_not_cached`

### Requirement: Run manifest

Each run SHALL have a manifest at `comparisons/<run_id>/run.json`. It SHALL record:

- the run id (UUIDv7) and the start and end times;
- the tool's git commit;
- each model's registry entry (key, repository, revision, licence, library versions and decoding parameters);
- the baseline transcript provenance;
- the recordings with their audio sha256 and duration;
- the sample facts copied from `sample.json` (qualifying count, count left out, groups and seed);
- the status, timing and error of each `(model, recording)` pair;
- for each pair of an LLM decoder, the cuts that reached the token cap (truncated);
- for each recording, from a re-run of the production VAD: the number of VAD chunks with no baseline segment (chunks the baseline
  dropped as empty) and the number of baseline segments with no VAD chunk;
- the `STT_CHUNK_MAX_S` value and the sherpa-onnx version the VAD re-run used.

The VAD re-run SHALL use the production VAD code with the pinned Silero model and the install's `STT_CHUNK_MAX_S`, and SHALL compare
the chunks after the hard chunk limit. A chunk SHALL match a baseline segment when both its start and its end are within one VAD
window (512 samples) of the segment's. The VAD re-run SHALL NOT change the cut list, which stays the baseline segments. The
manifest SHALL contain no transcript text.

#### Scenario: Chunks the baseline dropped are counted

- **WHEN** the re-run VAD gives 10 chunks after the hard limit for a recording whose baseline has 9 segments, each matching one of
  the chunks
- **THEN** the manifest records 1 dropped chunk and 0 unmatched segments for that recording
- **AND** every candidate transcribes the 9 baseline segments

#### Scenario: A long utterance split by the hard limit

- **WHEN** the VAD gives one 45 s chunk and `STT_CHUNK_MAX_S` is 30, and the baseline has a 30 s and a 15 s segment there
- **THEN** both segments match the two pieces after the limit
- **AND** nothing is counted as dropped or unmatched

#### Scenario: Baseline segment with no VAD chunk

- **WHEN** a baseline segment matches no re-run VAD chunk
- **THEN** the manifest counts it as unmatched for that recording
- **AND** the recording still runs on the baseline cut list

#### Scenario: Silero VAD missing from the compare cache

- **WHEN** `vi compare run` starts and the pinned Silero file is not in the compare cache
- **THEN** the command refuses to start with `model_not_cached`
- **AND** nothing is transcribed

#### Scenario: VAD re-run fails on one recording

- **WHEN** the VAD re-run raises an error for one recording
- **THEN** the manifest records null counts and the exception type for that recording
- **AND** the candidates still transcribe its baseline cut list

#### Scenario: Manifest is text-free

- **WHEN** a run completes
- **THEN** `run.json` contains ids, hashes, parameters, timings and statuses only
- **AND** no transcript words appear in it

### Requirement: Comparison data directory

`comparisons/` SHALL be a git-kept, content-ignored data directory. It SHALL contain a committed `.gitkeep`, and `.gitignore` SHALL
ignore everything else inside it. Candidate transcripts, spans, review files and audio clips SHALL be written only under it.

#### Scenario: Comparison outputs are not tracked

- **WHEN** a run and its review files exist under `comparisons/`
- **THEN** `git status` shows no new untracked files from `comparisons/`

### Requirement: Isolated runtime

The comparison SHALL run in its own `compare` image and its own `compare` Compose profile. Its ML dependencies SHALL be installed only
from the `compare` extra, which SHALL pin the libraries that produce transcripts to exact versions (torch, torchaudio,
transformers, accelerate, faster-whisper, ctranslate2 and tokenizers). The production `vi-py` image SHALL NOT include torch,
transformers or faster-whisper. The `compare` service
SHALL NOT connect to the database. Like the other services it SHALL drop all capabilities (`cap_drop: [ALL]`) and set
`no-new-privileges`. It SHALL load no `env_file` and receive no secret, so it holds neither the API key nor the database password.
Every host path it mounts SHALL come from a `VI_*` variable (ADR-0018), so throwaway stacks can redirect them, and its writable
caches SHALL live in named locations (the `compare-model-cache` volume, `/tmp`), ready for a read-only root file system.

#### Scenario: Transcript libraries pinned exactly

- **WHEN** the `compare` extra in `pyproject.toml` is inspected
- **THEN** torch, torchaudio, transformers, accelerate, faster-whisper, ctranslate2 and tokenizers each have an `==` pin
- **AND** torch is 2.11.0 and torchaudio 2.11.1

#### Scenario: Production image unchanged

- **WHEN** the production `vi-py` image is built after this change
- **THEN** importing `torch`, `transformers` or `faster_whisper` in it fails

#### Scenario: Compare service has no secrets

- **WHEN** the rendered Compose configuration of the `compare` service is inspected
- **THEN** it has `cap_drop: [ALL]` and `no-new-privileges`, no `env_file`, and no environment variable holding a key or password

#### Scenario: Host paths redirectable

- **WHEN** a throwaway stack sets the `VI_*` path variables
- **THEN** the `compare` service mounts the redirected paths and none of the project's real data directories

#### Scenario: Default stack does not start the compare service

- **WHEN** `make compose-up` starts the stack
- **THEN** the `compare` service is not started

