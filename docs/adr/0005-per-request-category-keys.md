# ADR-0005: Per-request category keys for the LLM instead of UUIDs or slugs

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 3 (resolved decision 12, slug dropped)
- Context: Categories are identified by a permanent UUID and have an editable name; there is no slug. The model must reference categories in structured output without inventing identifiers, and prompts should stay short and correct if a name changes between runs.
- Decision: For each request the prompt lists `C1: Journal (journal) — <description>`, `C2: ...`. The structured-output schema constrains `best_existing.key` to those keys (an enum). The code keeps the key to (UUID, version) map for that request and translates the result back. The validator rejects unknown keys (`unknown_key`) and the repair loop asks for correction.
- Consequences:
  - Short prompts; the model cannot invent a valid-looking identifier; stays correct across renames.
  - The map must be built and stored per request; the classifier fingerprint includes the sorted (category_id, version) pairs.
  - Keys are meaningless outside one request, so logs and `validation_log` entries need the map to interpret.
- Alternatives considered:
  - UUIDs in the prompt: long, error-prone for the model.
  - Slugs: dropped as a concept in round 3; would add a second identity to keep unique and stable.
  - Using editable names as identifiers: break when a name is edited.
