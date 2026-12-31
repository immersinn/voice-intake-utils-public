# ADR-0017: The fake speech engine and fake model can run in a stack, only behind an explicit opt-in

- Status: Accepted (2026-11-21; confirmed by the user 2026-11-22, round 12 Q2 (a)) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 12 Q2
- Context: The end-to-end tests, the CI `e2e` job and the UAT walkthrough need a whole stack (API, worker, UI, database) whose transcripts and classifications are deterministic and free of the Parakeet model and the Claude API. Until M4 the fakes existed only as in-process test doubles. A fake that a typo in the real `.env` could select would answer for real recordings with canned text and mislabel them as transcribed and categorised.
- Decision: `STT_ENGINE=fake` (`stt/fake.py`, `FixtureEngine`) and `LLM_PROVIDER=fake` (`tagging/fake_llm.py`, a chat model behind the same LangChain graph) are selectable in any stack, but `Settings` refuses to load when either is set without `VI_ALLOW_FAKES=true` (default `false`), so every service fails to start on the mistake. `FAKE_FIXTURES` names a JSON file of canned transcripts and classifications keyed by the audio sha256; audio with no entry gets a fixed default. The worker logs one WARNING at start naming each fake in use, transcripts record engine and model `fake` and suggestions provider `fake`, and `GET /api/health` reports `stt_model_cached` and `llm_key_configured` as `true` when the matching fake is on so the UI shows no missing-model or missing-key warning. The fakes sit behind the unchanged engine and chat-model interfaces (ADR-0014).
- Consequences:
  - The same images run the live stack and the test stacks; what CI exercises is what ships, minus the model.
  - A real `.env` needs two deliberate lines to get a fake, and the stored `fake` labels make canned data recognisable afterwards.
  - The fakes ship in the production image, as dead code unless opted into; their guard (`Settings`) and the health behaviour are tested.
  - Fixture format is a maintained interface (docstring of `stt/fake.py`); the fixture text must be distinctive because the fake model finds its entry by transcript.
- Alternatives considered:
  - The same values without the extra switch (WARNING and labels only): a typo in `.env` would still start a stack that hides real recordings behind canned answers.
  - Fakes only in a separate test image (`vi-py:test`): a second image to build and keep in step, and CI would test something other than the shipped image.
