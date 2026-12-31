# note-tagging Specification

## Purpose
Sort each finished transcript into a category with an LLM reached through LangChain, validate the answer and place it in a review queue. Created by the change `add-voiceintake-initial-scope` (archived 2026-11-22).
## Requirements
### Requirement: Category registry without a fallback category
The system SHALL maintain a registry of categories ("boxes"). Each category SHALL have a permanent UUID identifier, an editable name,
a kind (`journal`, `article` or `project`), a description, an origin (`seed`, `suggested` or `human`) and an active flag. There SHALL be
no separate slug: the UUID is the stable identifier and the name is the human-readable label. Names SHALL be unique,
case-insensitively, across active and inactive categories. The initial seed set SHALL be exactly **Journal** (kind `journal`),
**Article** (kind `article`) and **VoiceIntake** (kind `project`). The system SHALL NOT provide or accept a catch-all category: the
reserved list (`other, misc, miscellaneous, uncategorized, uncategorised, general, unknown, none`, fixed in code, not configuration)
is rejected case-insensitively by the API, the UI and the classifier validator, and enforced by a database CHECK constraint.
Origin `seed` is the migration seed, `suggested` is a category created by accepting a classifier proposal, and `human` is a category
created on the Categories page.

#### Scenario: Fresh install
- **WHEN** the database is initialized
- **THEN** exactly three active categories exist: Journal, Article and VoiceIntake (kind `project`), all with origin `seed`

#### Scenario: Catch-all rejected
- **WHEN** a category is created or renamed through the API or the UI to a name on the reserved list (any letter case)
- **THEN** the change is rejected with HTTP 422 and field error `reserved_name`

#### Scenario: Duplicate name rejected
- **WHEN** a category is created or renamed to `journal` while a category named `Journal` exists (active or not)
- **THEN** the change is rejected with HTTP 422 and field error `duplicate_name`

#### Scenario: Rename keeps identity
- **WHEN** the user renames `VoiceIntake` to `Voice Intake`
- **THEN** the category keeps its UUID, all existing suggestions, reviews and assignments still point to it, and its version increases by 1

### Requirement: Category definitions stored and versioned in the database
Category definitions, including the seed set and its descriptions, SHALL be stored in PostgreSQL. Each category SHALL have an integer
`version`, starting at 1. Every edit to a category's name, description or kind, or to its active flag, SHALL increment its version by
exactly 1 and SHALL append an immutable `category_versions` row holding the full definition at that version, `edited_by`, `edited_at`
and an optional `change_note`. Earlier versions SHALL never be modified.

#### Scenario: Seed versions
- **WHEN** the database is initialized
- **THEN** Journal, Article and VoiceIntake exist at version 1, each with one history row

#### Scenario: Edit a description
- **WHEN** the user edits the description of Article (currently version 1) and saves
- **THEN** Article is at version 2, its history holds both versions, and version 1's text is unchanged

#### Scenario: Save without changes
- **WHEN** the user saves a category without changing any field
- **THEN** the API returns 200, the version does not change and no history row is added

### Requirement: Category management UI and API
The system SHALL provide a Categories page and API (`GET/POST /categories`, `PATCH /categories/{id}`, `GET /categories/{id}/versions`).
The page SHALL list every category with its name, kind, description, current version, origin, active flag and usage count (number of
recordings assigned to it). It SHALL allow creating a category (origin `human`, version 1), editing name, description and kind with an
optional change note (which creates a new version), deactivating and reactivating categories, and viewing a category's version history
with a field-by-field comparison of any two versions. Every save SHALL carry `expected_version`.

#### Scenario: View categories
- **WHEN** the user opens the Categories page
- **THEN** all categories are shown with name, kind, description, version, origin, active flag and usage count

#### Scenario: View history
- **WHEN** the user opens the history of a category at version 3 and selects versions 1 and 3
- **THEN** versions 1–3 are listed with `edited_at`, and each of name, kind, description and active is shown side by side for the two selected versions with changed fields highlighted

#### Scenario: Concurrent edit
- **WHEN** the user saves an edit with `expected_version = 2` while the category is already at version 3
- **THEN** the API returns 409 Conflict and the UI reloads the current version

### Requirement: Automated classification of transcripts
The system SHALL classify each `done` transcript by sending its first `TAG_N_CHARS` characters (default 2000), the list of active
categories (name, kind and description at their current versions) and the recording's source folder name as a weak hint, to an LLM
through a LangChain chat model with structured output (`Classification` schema, design D5). The classifier SHALL be a single reusable
LangGraph component whose steps (prompt building, model call, validation, repair and finalization) are graph nodes. The same component
SHALL be used by the worker, the CLI and the API's re-tag endpoint. It SHALL NOT read from or write to the database itself.
Categories SHALL be referenced in the prompt and in the model's output by short per-request keys `C1`…`Cn`, which the system maps back
to category UUIDs. UUIDs SHALL NOT be sent to the model. The default provider SHALL be the Claude API (`LLM_PROVIDER = anthropic`,
`LLM_MODEL = claude-haiku-5-5`). The provider and model SHALL be swappable through configuration alone.
Every stored suggestion SHALL record `input_sha256`, the sha256 of the rendered messages (system and user) of the first model call of
its classification (not of a repair call). The hash SHALL be text-free, and SHALL be reproducible from the stored classifier version
(prompt template, `n_chars`, category snapshot), the recording's folder hint and the transcript file, so that an evaluation can check
that it rebuilt the exact classifier input (round 11 Q3).

#### Scenario: Confident match
- **WHEN** a fake chat model returns `best_existing = {C1, 0.91}` for a transcript
- **THEN** a tag suggestion is stored with the category mapped from `C1`, confidence 0.91, the rationale and the alternatives with confidences

#### Scenario: Swap model
- **WHEN** `LLM_MODEL` is changed and the worker restarted
- **THEN** classification uses the new model with no code changes, and its suggestions reference a new classifier version

#### Scenario: Input hash can be rebuilt
- **WHEN** a suggestion is stored, and the first-call messages are then rebuilt from its classifier version (prompt template, `n_chars`, category snapshot), the recording's folder hint and the first `n_chars` of the transcript file
- **THEN** the sha256 of the rebuilt messages equals the suggestion's `input_sha256`, and the column holds only the hash, no transcript text

### Requirement: Always choose a best existing category
Every suggestion SHALL name the most likely existing category, even when confidence is low. "No category" SHALL NOT be a valid
classifier output.

#### Scenario: Weak fit
- **WHEN** the model returns `best_existing` with confidence 0.30 and no new category
- **THEN** the suggestion stores that category with confidence 0.30 and bucket `low`

### Requirement: New category proposals
The classifier output MAY include a new-category proposal (name, kind, description, rationale). When present, the proposal SHALL be
stored alongside the best existing category and SHALL NOT create a category until a human accepts it.

#### Scenario: New category proposed
- **WHEN** the model proposes a new `project` category named "Home Renovation" for a transcript
- **THEN** the suggestion stores the proposal and the best existing category, its bucket is `new`, and the category registry is unchanged

### Requirement: Confidence bucketing
Each suggestion SHALL be assigned exactly one review bucket. `new` applies if a new category is proposed. Otherwise `high` applies if
the best existing confidence ≥ `TAG_T_HIGH` (default 0.80), and `low` applies in all other cases.

#### Scenario: High bucket
- **WHEN** the best existing confidence is 0.91 and no new category is proposed
- **THEN** the bucket is `high`

#### Scenario: Low bucket
- **WHEN** the best existing confidence is 0.55 and no new category is proposed
- **THEN** the bucket is `low`

### Requirement: Classifier versioning
The system SHALL record a classifier version for every suggestion. A version is identified by the fingerprint
`sha256(provider, model, prompt_template_hash, n_chars, schema_version, sorted((category_id, category_version)) over active categories)`.
Any change to these SHALL produce a new `classifier_versions` row with a snapshot of the categories used. Existing versions SHALL NOT be mutated.

#### Scenario: Category added
- **WHEN** a human accepts a new category
- **THEN** the next classification run creates and references a new classifier version, and earlier suggestions keep their original version

#### Scenario: Category description edited
- **WHEN** a category moves from version 1 to version 2
- **THEN** the next classification run uses the version-2 description and references a new classifier version

#### Scenario: Deactivated category excluded
- **WHEN** a category is deactivated
- **THEN** it is not offered to the model, and the fingerprint changes

### Requirement: Category versions recorded on classifications
Every tag suggestion SHALL store `best_category_version`, the version of its suggested category as used in the prompt. Every review
decision SHALL store `final_category_version`, the version of its final category at the time of the decision.

#### Scenario: Suggestion records category version
- **WHEN** a transcript is classified as Journal while Journal is at version 2
- **THEN** the suggestion stores `best_category_version = 2`

### Requirement: Edited categories flag pending suggestions
Editing a category SHALL always be allowed, even while suggestions that use it are pending. After an edit, every `pending` suggestion
whose `best_category_id` is the edited category and whose `best_category_version` is lower than the new version SHALL be shown in the
review UI with a "category edited since this suggestion" flag. Each flagged item SHALL offer a re-tag action, and each queue SHALL offer
"re-tag all flagged". Flagged items SHALL NOT be re-tagged automatically, and the reviewer MAY still accept, change or reject them
without re-tagging.

#### Scenario: Pending suggestion made with an older definition
- **WHEN** the user edits Journal from version 2 to version 3 while two pending suggestions point to Journal at version 2
- **THEN** both are shown with the flag and a re-tag button, the Categories page shows "2 pending suggestions flagged", and neither is re-tagged automatically

#### Scenario: Re-tag a flagged item
- **WHEN** the reviewer clicks re-tag on a flagged item
- **THEN** a `tag` job is queued for its transcript; when the job stores its new suggestion, the old suggestion is marked `superseded` in the same transaction and the new one appears in its bucket

#### Scenario: Re-tag job fails
- **WHEN** a re-tag job fails
- **THEN** the old suggestion remains `pending` and unflagged-or-flagged as before, and the failure is shown on the status page

#### Scenario: Accept without re-tagging
- **WHEN** the reviewer accepts a flagged suggestion as-is
- **THEN** the review records the category's current version as `final_category_version`

### Requirement: Output validator with self-healing repair
Every classifier response SHALL pass through a deterministic validator before anything is stored. The validator SHALL check:
- the output parses against the `Classification` schema;
- every category key (best and alternatives) is one that was sent in the request;
- alternatives are distinct and do not repeat the best key;
- all confidences are in [0,1], and no alternative's confidence is above the best's;
- the rationale is non-empty;
- if a new category is proposed, its name is non-empty, at most 60 characters, not reserved and not a case-insensitive duplicate of an
  existing name (active or inactive), its kind is valid, and its description is non-empty.

When validation fails, the system SHALL send a repair request in the same conversation. The repair request SHALL contain the model's
previous output and, for each error, its code, a one-line message and the valid options, and SHALL ask for a corrected answer. It SHALL
make at most `TAG_MAX_REPAIRS` (default 2) repair attempts, so at most `TAG_MAX_REPAIRS + 1` model calls per tagging job, not counting
transport retries. If the output is still invalid after the last repair, the job SHALL be marked `failed` with `error_code = invalid_output`.
Every attempt's errors SHALL be recorded in `validation_log` on the suggestion (when one is stored) or in `jobs.last_error`.

#### Scenario: Valid on first try
- **WHEN** the first response passes validation
- **THEN** the suggestion is stored with `repair_attempts = 0` and an empty `validation_log`

#### Scenario: Repaired after an unknown key
- **WHEN** the first response names key `C7` but only `C1`–`C3` were sent
- **THEN** a repair request is sent containing error code `unknown_key`, message "unknown category key C7; valid keys are C1, C2, C3"
- **AND** when the second response is valid, the suggestion is stored with `repair_attempts = 1` and the first attempt's errors in `validation_log`

#### Scenario: Repair proposes a reserved name
- **WHEN** a response proposes a new category named `Other`
- **THEN** the repair request contains error code `reserved_name` and asks for a specific category name or for no new category

#### Scenario: Repairs exhausted
- **WHEN** the response is still invalid after `TAG_MAX_REPAIRS` repair attempts
- **THEN** the job is `failed` with `error_code = invalid_output`, the errors from all attempts are stored in `jobs.last_error`, and the status page shows it with a Retry button

### Requirement: Transport failure handling
Transport failures (HTTP 429, 5xx, timeouts) SHALL be retried with exponential backoff, at most `LLM_TRANSPORT_RETRIES` (default 3)
times per model call. These retries SHALL be counted separately from validation repairs. After that, the job SHALL be requeued with
backoff up to `JOB_MAX_ATTEMPTS`, and then marked `failed` with `error_code = llm_unavailable`. Authentication failures SHALL NOT be
retried: the job is marked `failed` with `error_code = auth_error` on the first such response.

#### Scenario: Rate limited during a repair
- **WHEN** a repair request receives HTTP 429 and the retry succeeds
- **THEN** `repair_attempts` is unchanged and processing continues

#### Scenario: Missing API key
- **WHEN** the Claude API key is missing or invalid
- **THEN** the job is `failed` with `error_code = auth_error` after a single model call, `transcribe` jobs keep running, and the status page shows `auth_error` on the recording

### Requirement: Re-tagging
The user SHALL be able to re-run tagging for one transcript (`vi tag --transcript ID`, or the API re-tag endpoint), for every
transcript (`vi tag --all`), or for every transcript whose recording has no category assignment and is not discarded
(`vi tag --all --pending-only`). `vi tag --pending` SHALL queue tagging for every `done` transcript of a recording that is not
discarded and that has neither a `tag` job nor a pending suggestion (a sweep for missed ones). Discarded recordings are never
queued. These commands only queue `tag` jobs; the worker runs the classifier. A re-transcription queues a `tag` job for the new
transcript through the existing chain.
Re-running SHALL create new suggestions under the current classifier version. When the new suggestion is stored, every `pending`
suggestion of any transcript of the same recording SHALL be marked `superseded`, so a recording has at most one `pending`
suggestion. A `tag` job whose transcript is no longer `done` when its result is stored (it was replaced by a re-transcription
while the model call ran) SHALL store nothing, complete, and in the same transaction queue a `tag` job for the recording's
current `done` transcript. A re-transcription that finds a queued `tag` job for the recording SHALL point it at the new
transcript, since the queue keeps one active `tag` job per recording. Re-tagging SHALL NOT change any existing review or category
assignment.

#### Scenario: Re-tag only unreviewed recordings
- **WHEN** the user runs `vi tag --all --pending-only`
- **THEN** only transcripts whose recording has no category assignment (and is not discarded) get new suggestions

#### Scenario: Re-tag a reviewed recording
- **WHEN** the user runs `vi tag --all` and a recording already has a category assignment
- **THEN** a new `pending` suggestion is created and shown in its queue with the flag `already reviewed as <category>`, and the assignment is unchanged until the reviewer decides on it

#### Scenario: Re-transcribed note replaces its pending suggestion
- **WHEN** recording R has a `pending` suggestion S1 on its superseded version 2 transcript and the tag job for version 3 stores suggestion S2
- **THEN** S1 is `superseded`, S2 is `pending`, and the review queue lists R once, with S2

#### Scenario: Old suggestion stays until the new one exists
- **WHEN** R's version 3 transcript is `done` and its tag job has not run yet, or failed with `auth_error`
- **THEN** S1 is still `pending` and reviewable, and its excerpt is read from `transcriptions/_superseded/R.v2.md`

#### Scenario: Reviewed while re-transcribing
- **WHEN** the reviewer accepts S1 while R's re-transcription is running
- **THEN** the review and assignment are stored against S1, and S2 later arrives `pending` flagged `already reviewed as <category>`

#### Scenario: Decision on a superseded suggestion
- **WHEN** the reviewer submits a decision on S1 after S2 superseded it (a stale screen)
- **THEN** the API answers 409 `stale_status` and nothing is stored

#### Scenario: Tag job for a replaced transcript
- **WHEN** a tag job for version 2 is running its model call and the switch to version 3 commits before it stores its result
- **THEN** the version 2 job stores no suggestion, completes and queues a `tag` job for version 3, and the version 3 suggestion is the only `pending` one

#### Scenario: Queued tag job re-pointed
- **WHEN** a `tag` job for version 2 is still queued when the switch to version 3 commits
- **THEN** that job now names version 3, no second active `tag` job exists for the recording, and version 3 is tagged once

#### Scenario: Re-tagged reviewed notes stay out of bulk accept
- **WHEN** the High queue holds 5 re-tagged notes flagged "already reviewed" and 3 new notes, and the reviewer confirms bulk accept
- **THEN** the 3 new notes are accepted and the 5 flagged notes are reported skipped

