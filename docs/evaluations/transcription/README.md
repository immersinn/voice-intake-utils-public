# Transcription model evaluations

Each file here is the text-free aggregate report of one run of the comparison tool (`vi compare`, ADR-0021), copied by
`make compare-publish RUN=<run_id>` (the default `DEST`) and committed. The steps are in `docs/runbook.md`, "Comparing
transcription models". The full reports, the transcripts and the review files stay in `comparisons/`, which git ignores.

| Run | Date | Recordings | Models | Recommendation (meaning errors per 1,000 words) |
| --- | --- | --- | --- | --- |
| [`01a20aec`](../../../openspec/changes/archive/2026-12-12-compare-transcription-models/results/01a20aec-40bc-7516-a185-2815ba87a6ae.md) | 2026-12-07 | 20 | 6 | `fluid-speech-pro` 9.5, against the production int8 Parakeet's 16.8 |

The first run was published by the change `compare-transcription-models` into its own `results/` folder, which moves into the
OpenSpec archive with the change. Later runs land in this folder.

## How the transcription model was chosen

- **Setup (November 2026).** The first transcripts of the initial setup came from Whisper `small.en`; one of them is still in
  the database. The initial change then chose NVIDIA Parakeet-TDT 0.6B v3, int8, run on the CPU through sherpa-onnx
  (ADR-0006), on published leaderboard figures for speed and accuracy, and transcribed every recording with it. Re-transcribing
  was left to a later benchmark (ADR-0009).
- **The comparison (2026-11-19 to 2026-12-07).** The change `compare-transcription-models` built that benchmark. There were no
  reference transcripts, so it compared models with each other (ADR-0021). The production model and five candidates (fp32
  Parakeet, Fluid Speech Pro, Whisper `large-v3`, Qwen3-ASR 1.7B and Granite Speech 5.0 2B) transcribed the same cuts of 20
  sampled recordings. Wherever the models disagreed, an agent graded the span from the text, blind to the model names, and
  the user confirmed or overrode each grade, with audio clips for the spans the text could not settle: 542 spans, none left
  unresolved. The decision rule, fixed before the run, was the fewest `meaning` errors per 1,000 words, with no margin.
- **The result.** Fluid Speech Pro, a fine-tune of Parakeet v3 that runs in the production recognizer, made 9.5 meaning
  errors per 1,000 words against 16.8 for the production model; the 95 % interval of the difference, −10.1 to −4.5, excludes
  zero. Qwen3-ASR also rounded to 9.5 and lost the tie on minor errors. fp32 Parakeet, at 10.6, showed that most of the gap
  came from the int8 quantization. Re-tagging every model's transcript gave categories whose agreement with the reviewed ones
  stayed within the tagger's own noise of the production model's, except Whisper's, whose difference (0.95 against 0.85)
  equalled the noise floor, which the report does not count as within it. Tag agreement did not weigh in the choice (design
  row 82 of the change).
- **The decision (2026-12-11).** The user accepted the report and chose to adopt Fluid Speech Pro.
- **Adoption (2026-12-15).** The change `adopt-fluid-speech-pro` (ADR-0022, which supersedes ADR-0009) pinned Fluid Speech
  Pro in the production recognizer, baked into the `vi-worker` image, and switched the live stack to it: the 25 reviewed,
  non-discarded recordings were re-transcribed and re-tagged, the int8 Parakeet transcripts kept as superseded versions under
  `transcriptions/_superseded/`. Production now runs `FluidVoice-Labs/fluid-speech-pro-onnx` at `rev:fa588e9f87f1b9ad`.
