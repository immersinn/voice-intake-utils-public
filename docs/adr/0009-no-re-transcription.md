# ADR-0009: No re-transcription in the initial scope

- Status: Superseded by [ADR-0022](0022-adopt-fluid-speech-pro.md) (2026-12-13) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 4 Q3 (resolved decision 17)
- Context: Re-transcribing would require versioning and replacing finished transcripts, which downstream tags depend on. The only transcript worth replacing is the imported `small.en` test. Engine comparison is deferred to a benchmark change.
- Decision: A recording with a `done` transcript is never transcribed again; `vi transcribe --recording <id>` exits 2 "already transcribed", and a `done` transcript at claim time makes the job finish with no work. Failed transcriptions can be retried. The only superseded transcript is the backfill import (v1, `small.en`), moved to `transcriptions/_superseded/`; a partial unique index allows at most one `done` and one `running` transcript per recording.
- Consequences:
  - Simple invariant: one current transcript per recording; tags always refer to it.
  - Switching `STT_MODEL` (for example to English-only v2) affects only recordings transcribed afterwards.
  - A future change must introduce re-transcription and its tag implications deliberately.
- Alternatives considered:
  - Re-transcribe on model change: needs transcript versioning across tags and reviews; deferred.
  - Allow manual re-transcription: same cost; left to the benchmark change.

See also: the benchmark this ADR left re-transcription to is the change `compare-transcription-models` ([ADR-0021](0021-reference-free-model-comparison.md)). It only compares models and re-transcribes nothing in the pipeline. Adopting a new model is a follow-up change that re-transcribes and supersedes this ADR.

Superseded (2026-12-13): [ADR-0022](0022-adopt-fluid-speech-pro.md) allows re-transcription of a transcript made by a model other than the configured one, keeps the replaced transcript as `superseded`, and starts it from the CLI (`vi transcribe --outdated`). A transcript made by the configured model is still never transcribed again.
