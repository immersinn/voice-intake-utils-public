# ADR-0015: Record how a review was made and what the classifier was sent, so later changes can evaluate tagging and transcription

- Status: Accepted (2026-11-19) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 11 Q1 to Q4 (design rows 52 to 55)
- Context: The change `compare-transcription-models` will judge candidate transcription models, and the first tags and the review decisions are the only ground truth the pipeline produces. As planned, a bulk accept was indistinguishable from a considered one, the reviewer, who is the only one who hears the audio, had no way to say that a transcript was wrong, nothing showed that a suggestion's classifier input could be rebuilt, and telemetry held no review signal at all.
- Decision: Four additions, all in migration `0005`. `reviews.method` (`single` or `bulk`, check `ck_reviews_method`): only the bulk accept writes `bulk`. `reviews.transcript_issue` (boolean, default false) and `reviews.note` (text, nullable) on every decision, discard included; the API trims the note, stores a blank one as null and refuses more than 500 characters, and the note stays in the database: it is never logged, put on a span or used as a metric attribute. `tag_suggestions.input_sha256`: the sha256 of the first model call's messages, which holds no text; the messages are a pure function of the stored classifier version (prompt template, `n_chars`, category snapshot), the folder hint and the transcript text, and a test rebuilds the hash from those stored rows and the transcript file. Counter `vi.review.decisions` with the attributes `action`, `bucket`, `method` and `transcript_issue`, and no ids and no text.
- Consequences:
  - An evaluation can weight bulk accepts differently or leave them out, treat `transcript_issue` as a direct human signal about transcript quality, and check that it re-created the exact classifier input before it re-tags another model's transcript.
  - Existing rows stay valid: reviews read back `single`, false, null, and suggestions made before the migration have a null hash.
  - The prompt template and message rendering are now an interface: changing them changes the classifier fingerprint (a new classifier version), and `input_sha256` only checks the rebuild for a stored version, so the rendering code must stay able to rebuild old versions or the old hashes stop being checkable.
  - The note is user text kept in the database and returned by the decision and recording-detail endpoints, so it is part of any database backup and must never be copied into logs or telemetry; database errors record only their type for that reason (ADR-0016).
  - The review UI carries a checkbox and a note field on every decision, cleared for each item.
- Alternatives considered:
  - Leaving a bulk accept as an ordinary accept: loses the weaker signal's label.
  - A checkbox without a note: cheaper, but a flag alone does not say what was wrong.
  - Storing the rendered prompt instead of its hash: would put transcript text into a second table.
  - No telemetry for decisions (the database is the record): the JSONL files rotate after a few days and a dashboard would need a query.
