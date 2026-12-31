# ADR-0006: Parakeet-TDT 0.6B v3 via sherpa-onnx on CPU

- Status: Accepted (2026-11-12); the model choice is superseded by [ADR-0022](0022-adopt-fluid-speech-pro.md) (2026-12-13), which adopts `fluid-speech-pro`; the runtime (sherpa-onnx on CPU behind `SttEngine`, VAD chunking) stands · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 2 (resolved decisions 1 and 8); 4 Q4 (resolved 18)
- Context: The host has no GPU (14 cores, 37 GB RAM). Transcription must run locally, with audio never sent to an external service, and the user chose Parakeet. Third-party speed and accuracy figures are unverified on this host.
- Decision: Default engine is NVIDIA Parakeet-TDT 0.6B v3, int8 ONNX, run on CPU through sherpa-onnx inside the worker container, behind an `SttEngine` interface. PyAV decodes to 16 kHz mono; Silero VAD splits chunks of at most `STT_CHUNK_MAX_S` (30 s); timestamps are offset back. Model files (about 0.7 GB) download once into the `model-cache` volume with a pinned checksum (ADR-0013). CC-BY-4.0 attribution goes in `NOTICE` and transcript front matter.
- Consequences:
  - Local, offline after first download; native word timestamps; the real-time factor is recorded per transcript (`vi.stt.rtf`) to verify the claimed 18-30x.
  - v3 is multilingual (25 European languages) but sherpa-onnx reports no language, so `language` is null (round 8 Q1); English-only v2 is a config switch.
  - VAD chunking may split mid-word or drop quiet speech; spot-check against the existing `small.en` transcript.
  - Benchmarking against Whisper is a later change; no faster-whisper dependency is added. Done by `compare-transcription-models`
    (ADR-0021, 2026-12-07; result in `docs/evaluations/transcription/`): this model stays in production until an adoption change
    replaces it.
- Alternatives considered:
  - Whisper `large-v3-turbo`: higher WER (about 7.8% vs 6.3%) and slower on CPU per the Open ASR leaderboard.
  - Whisper `small.en` / faster-whisper: used for the quick test transcript only; deferred to the benchmark change.
  - NeMo runtime directly: heavier than sherpa-onnx ONNX on CPU.

Update (2026-12-13): [ADR-0022](0022-adopt-fluid-speech-pro.md) replaces the model with `fluid-speech-pro` (a fine-tune of this model) in the same runtime; `engine` stays `parakeet`.
