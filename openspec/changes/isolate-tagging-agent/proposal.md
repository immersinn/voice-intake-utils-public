## Why

The user's review of `docs/security.md` at gate M4 of `add-voiceintake-initial-scope` (UAT M4 step 2) asked for this as a stub:
"we should likely run the agent in an isolated docker container to further limit exposure to keys, the local system, etc. and
ensure reproducibility. This service would be called by the API, and any tools or calls the agent needed to make would be
handled by a side-car container that pre-screened and routed the agent's requests."

Today the LangGraph classifier runs inside the worker. The worker also reads `raw-data/`, writes `transcriptions/` and connects to
the database. The shared `.env` puts `ANTHROPIC_API_KEY` in the `api`, `migrate` and `cli` containers as well (finding F2,
accepted in round 13 Q1 until a change like this one). This is a stub; the proposal, design and tasks are written when it is
picked up.

## What Changes

- A separate agent service runs the classifier. It is the only container that holds the Anthropic key, and it has no access to
  the database, the data folders or the host.
- A side-car in front of it screens and routes every outbound call the agent makes: model calls to the Anthropic API only, and
  any future tool calls through an allowlist.
- Callers ask the agent service for a classification and get the structured result back. The user named the API as the caller.
  Today tag jobs run in the worker, so the design decides who calls it.
- Reproducibility: the image, model name, prompt and parameters of a call are pinned and recorded. Suggestions already store the
  prompt's sha256 (design row 54).

## Capabilities

### New Capabilities

- `tagging-agent-service`: the isolated agent and its request-screening side-car.

### Modified Capabilities

- `note-tagging`: classification goes through the agent service.
- `platform-runtime`: the new services, their networks, and the key reaching one container only.

## Impact

- `deploy/compose.yaml` (two services, an internal network, egress only through the side-car), `src/voiceintake/tagging/` and
  `worker/tag.py`; the throwaway stacks and the fake LLM (ADR-0017) must work through the new path too.
- Resolves finding F2 in `docs/security.md`. Overlaps with `harden-container-runtime` (read-only filesystems).
- Depends on `add-voiceintake-initial-scope` being merged.
- **`compare-transcription-models`:** its `vi compare tag` re-tags transcripts with a stored classifier version and today runs in
  the `cli` service, which holds the key. It gets the chat model through one factory in the comparison code (that change's design
  D16, round 4 Q1, user 2026-11-23): `make_chat_model(provider, model, settings)` in `src/voiceintake/compare/tag.py`, which
  calls LangChain's `init_chat_model`. That change landed first (checked at its close-out, task 9.3, 2026-12-07), so this change
  moves that function to call the agent service, re-runs the `vi compare tag` tests on the new route
  (`tests/compare/test_tag.py`: the scripted fake chat model from `tests/tagging/fake_llm.py` patched in for `make_chat_model`,
  and `test_chat_model_factory_uses_the_given_provider_and_model` for the factory itself), and updates `docs/interfaces.md`
  (`vi compare tag`), `docs/runbook.md` and the `downstream-signals` spec where they say the re-tag runs in `cli`.
