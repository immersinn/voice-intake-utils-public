# compare-transcription-models

A reusable, offline, reference-free evaluation of transcription models. It compares the production model with up to five
candidates on a sample of real recordings, using agent-graded and user-adjudicated discrepancy review. It also uses downstream
signals from the pipeline itself: tag agreement against the reviewed categories, and pipeline signals per model version.

The initial change (`add-voiceintake-initial-scope`) is on `main`, and the plan was re-checked against it on 2026-11-22. Seed brief:
`transcript-model-compare.md`. Open decisions: `questions/`.
