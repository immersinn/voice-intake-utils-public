# downstream-signals Specification

## Purpose
Measure what a transcription model changes downstream: tag agreement of each model's transcripts with the reviewed categories against the tagger's own noise floor, and pipeline signals per transcript model version. Created by the change `compare-transcription-models` (archived 2026-12-12).

## Requirements
### Requirement: Where the downstream commands run

`vi compare sample` (spec `transcription-comparison`), `vi compare tag` and `vi compare signals` SHALL run in the `cli` service,
which has the database, the API key and the tagging code. They SHALL NOT run in the `compare` service.

- **Database:** they SHALL read it only inside read-only transactions and SHALL NOT write any row.
- **Files:** they SHALL write only under `comparisons/<run_id>/`.
- **Imports:** they SHALL NOT import torch, transformers or faster-whisper.
- **Telemetry:** `vi compare tag` SHALL NOT call `instrument_langchain()`, so no prompt or response content is traced (ADR-0016).
  The `vi compare` commands set up no telemetry exporter, so the classifier graph's `vi.tagging.repairs` and `tagging.*`
  signals from a comparison run are not exported, and production tagging counts do not include its calls (design row 85).

#### Scenario: No database writes

- **WHEN** `vi compare tag` runs on a run with 20 eligible recordings
- **THEN** the `tag_suggestions`, `reviews`, `classifier_versions`, `jobs` and `recordings` tables are unchanged afterwards

#### Scenario: No content tracing

- **WHEN** `vi compare tag` runs
- **THEN** `instrument_langchain()` is not called
- **AND** no span or log line from the run holds an excerpt, a prompt or a rationale

#### Scenario: Runs without the compare extra

- **WHEN** `vi compare tag` is run in the production `vi-py` image
- **THEN** it completes without importing torch, transformers or faster-whisper

#### Scenario: No text in any output or message

- **WHEN** the transcript segments, a hypothesis, a category name and description in the snapshot, a reviewer note and the
  scripted model's rationale and proposed category all hold the word `zebracorn`, and `vi compare tag` and `vi compare signals`
  run, one of them through a failing pair
- **THEN** `zebracorn` appears in none of `tags.jsonl`, `tags-summary.json`, `signals.json`, the command output or an error
  message

### Requirement: Eligible recordings for tag agreement

A recording in the run SHALL be eligible for tag agreement when it is not discarded (`discarded_at` is null) and its current
assignment comes from a review of a suggestion made from the baseline transcript. The assignment SHALL be followed from
`recordings.assigned_review_id` to the review and from `reviews.suggestion_id` to its suggestion, not by taking the newest
suggestion of the recording: a later `vi tag --all` can create a newer pending suggestion while the assignment stays. A discard
clears the assignment, so such a review is never a `discard`. The review's final category SHALL be the target label. For `reject_new` that is the existing category the
reviewer chose. Recordings that are not eligible SHALL be counted in the output with one of
these reasons:

- `no_review` (no assignment, or the assigned review has `undone_at` set, as `vi compare sample` reads it);
- `discarded` (`discarded_at` set);
- `review_on_other_transcript`;
- `no_input_hash` (the reviewed suggestion has no `input_sha256`);
- `input_mismatch` and `baseline_copy_mismatch` (see below).

#### Scenario: Reviewed recording is eligible

- **WHEN** a recording's assignment comes from a `change` review on a suggestion made from its baseline transcript
- **THEN** it is eligible and its target is the review's final category and version

#### Scenario: Unreviewed recording

- **WHEN** a recording in the run has a `pending` suggestion and no assignment
- **THEN** it is not tagged and is counted with reason `no_review`

#### Scenario: Newer pending suggestion after the review

- **WHEN** a later re-tag has created a newer `pending` suggestion for a recording whose assignment still comes from an earlier review
- **THEN** the recording is eligible, and its suggestion is the one the assigned review decided

#### Scenario: Suggestion without an input hash

- **WHEN** the assigned review's suggestion has a null `input_sha256`
- **THEN** the recording is not tagged and is counted with reason `no_input_hash`
- **AND** the other recordings continue

#### Scenario: Review on another transcript

- **WHEN** the assigned review's suggestion was made from a transcript other than the baseline transcript
- **THEN** the recording is counted with reason `review_on_other_transcript`

#### Scenario: Discarded recording

- **WHEN** a recording has `discarded_at` set
- **THEN** it is not tagged and is counted with reason `discarded`

#### Scenario: New category accepted

- **WHEN** the review's action is `accept_new`
- **THEN** the target is "proposes a new category", because that category was not in the classifier's snapshot
- **AND** a model's re-tag matches the target when it proposes a new category

#### Scenario: Target as stored after a category edit

- **WHEN** the review's final category was renamed and moved to version 3 after the review, which stored version 2
- **THEN** the target is the stored category id and version 2

#### Scenario: Undone assigned review

- **WHEN** the recording's assigned review has `undone_at` set
- **THEN** the recording is counted with reason `no_review`, as `vi compare sample` leaves it out of its `reviewed` group

### Requirement: Faithful classifier input

For each eligible recording, `vi compare tag` SHALL classify every model's transcript with the classifier version of the reviewed
suggestion. That means:

- the same provider, model, prompt template, `n_chars` and schema version;
- the category snapshot exactly as stored in `classifier_versions.category_snapshot` (keys, names and descriptions), with no
  `category_versions` lookup;
- for the validator's duplicate-name check, the current names of the categories created at or before the suggestion's
  `created_at`, active or not, so a category that a later `accept_new` review created does not reject a proposal of it (user,
  2026-12-05);
- the recording's folder hint, which is `recordings.source_folder`, or "unknown" when it is null or blank.

The chat model SHALL be built from the classifier version's `provider` and `model`, not from `Settings.LLM_MODEL`, through one
chat-model factory in the comparison code, and only through LangChain (ADR-0014). That factory is the only place that changes if the
tagger moves to its own container.

The excerpt SHALL be built from the model's transcript segments the way production builds it: `prompt.transcript_text` joins the
segment texts and collapses whitespace, and `render_messages` cuts the result to `n_chars`. It SHALL NOT be read from the `.md`
transcript file.

Before tagging any model, the command SHALL rebuild the baseline's input from the baseline transcript JSON and compare its hash with
the suggestion's `input_sha256`. A baseline transcript JSON or a `category_snapshot` that cannot be read counts as
`input_mismatch`. The baseline is tagged from its copy in the run folder (`hyp/<baseline>/`), so that copy's text SHALL equal the
production transcript's text; when it differs or cannot be read, the recording is skipped with `baseline_copy_mismatch` (user,
2026-12-05) and the command exits 1 after the others.

The run's files decide what is tagged: the recordings of `sample.json`, the models of `run.json`, and for each model and
recording the hypothesis `hyp/<model>/<recording_id>.json` when its pair status in `run.json` is `done`. A pair that is not
`done`, or whose hypothesis is missing, is not a JSON object or has no `segments` list, is not tagged and is counted with reason
`no_hypothesis`; so is a hypothesis whose resolved path leaves the run's `hyp/` (a linked folder), which is not read. The
command exits 1 after the other pairs. A missing or malformed `sample.json` or `run.json`, or a `run.json` that names another
run, refuses the command (exit 2) before any model call, with the codes `vi compare metrics` uses; so does a model key in
`run.json` that is not a plain folder name (an absolute path, `..`, a separator or a NUL byte): `manifest_invalid` (design
row 85).

Errors from the model:

- the provider rejects the model as unknown, or the factory does not know the provider: `classifier_unavailable`, exit 2;
- the credentials are missing or rejected: `llm_auth_failed`, exit 2;
- every call of the run ended in `provider_error` or `llm_unavailable` (a run with fewer recordings than the stop below
  needs): `provider_failing`, exit 2, nothing written (design row 84);
- the classifier version's `schema_version` is not the current classifier schema: `schema_version_changed`, exit 2;
- transport retries used up, output still invalid after the last repair, or any other error that comes from the provider (it
  carries an HTTP status or is a provider exception): that repeat is recorded with `llm_unavailable`, `invalid_output` or
  `provider_error` and no label, and the command exits 1 after the others;
- two recordings in a row whose every call, for every model, ended in `provider_error` or `llm_unavailable` stop the run:
  `provider_failing`, exit 2 (user, 2026-12-05; counted per recording since design row 83), so a dead account, an outage or
  an unsupported output format does not replace earlier results with an all-failed run, while one excerpt, or one recording
  whose content the provider refuses for every model, fails only its own pairs (unless it is the only eligible recording,
  below); a recording with a success or an `invalid_output` resets the count;
- any other error (a fault in the code, not the provider) stops the command with exit 2, and its message says that
  `tags-summary.json` was not updated.

Before the first model call, the real run checks every classifier version's provider, so an unsupported one refuses the run
before any call is paid for.

A refusal or a stop (exit 2) writes neither output file, and a file from an earlier run stays as it was. An unexpected error
leaves `tags-summary.json` as it was; `tags.jsonl` may already hold the new run's lines, which the earlier summary's
`tags_sha256` then does not match (design row 83).

#### Scenario: Rebuilt input matches

- **WHEN** the rebuilt baseline input hashes to the stored `input_sha256`
- **THEN** every model of that recording is tagged

#### Scenario: Rebuilt input differs

- **WHEN** the rebuilt baseline input hashes to a different value
- **THEN** that recording is skipped with `input_mismatch` and the command exits 1 after the other recordings

#### Scenario: Excerpt built from segments

- **WHEN** a candidate's transcript has segments whose texts contain runs of spaces and line breaks
- **THEN** the excerpt joins the segment texts with whitespace collapsed and holds at most `n_chars` characters
- **AND** the `.md` transcript file is not opened

#### Scenario: Snapshot used as stored

- **WHEN** a category named in the snapshot was renamed or edited after the classifier version was made
- **THEN** the snapshot's stored name and description are still used, and no `category_versions` row is read

#### Scenario: Blank folder hint

- **WHEN** a recording's `source_folder` is null or blank
- **THEN** the folder hint is "unknown", as in production

#### Scenario: Model from the classifier version

- **WHEN** the classifier version's model differs from `Settings.LLM_MODEL`
- **THEN** the classifier version's provider and model are used

#### Scenario: Classifier model no longer available

- **WHEN** the provider rejects the classifier version's model as unknown
- **THEN** the command exits 2 with `classifier_unavailable` and tags nothing
- **AND** a `tags.jsonl` from an earlier run is unchanged

#### Scenario: Name created by a later accept_new

- **WHEN** a category was created by an `accept_new` review after the suggestion was made, and a model's re-tag proposes a new
  category with that name
- **THEN** the proposal passes validation with no repair, and the re-tag counts as proposing a new category

#### Scenario: Pair without a usable hypothesis

- **WHEN** one model's hypothesis for one recording is missing, a second one's has `segments` set to `null`, and a third pair's
  status in `run.json` is `failed`
- **THEN** those three pairs are counted with `no_hypothesis`, every other pair is tagged, and the command exits 1

#### Scenario: Run files unusable

- **WHEN** `sample.json` is missing, or `run.json` is missing, not a JSON object, names another run or names a model key
  such as `../other-run`
- **THEN** the command exits 2 with `run_not_found`, `run_not_started` or `manifest_invalid`, and no model call is made

#### Scenario: Hypothesis folder linked outside the run

- **WHEN** a candidate's `hyp/<model>` folder is a link to a folder outside the run
- **THEN** its pairs are not read or sent and count as `no_hypothesis`

#### Scenario: Unreadable baseline transcript

- **WHEN** an eligible recording's baseline transcript JSON is missing or is not a JSON object
- **THEN** that recording is counted with `input_mismatch` and the command exits 1 after the other recordings

#### Scenario: Failing repeats

- **WHEN** one repeat ends in `LlmUnavailable` and another in `InvalidOutput` after the last repair
- **THEN** each is a line in `tags.jsonl` with its error code and no label, the other repeats are tagged, and the command exits 1

#### Scenario: Other provider error

- **WHEN** one repeat's model call raises an error that is neither an auth, transport, not-found nor invalid-output error
- **THEN** that repeat is a line with `provider_error` and no label, the other repeats are tagged, and the command exits 1

#### Scenario: Baseline copy differs from production

- **WHEN** the baseline's copy in `hyp/` holds a different text from the production transcript JSON whose rebuilt input matches
- **THEN** the recording is counted with `baseline_copy_mismatch`

#### Scenario: Provider failing on every call

- **WHEN** a run of the baseline and one candidate that wrote results before is run again with `--repeats 3`, and every call
  of its first two recordings ends in `provider_error` or `llm_unavailable`
- **THEN** the command exits 2 with `provider_failing` after twelve calls, and the earlier `tags.jsonl` and
  `tags-summary.json` are unchanged

#### Scenario: Every call of a one-recording run fails

- **WHEN** a run with one eligible recording, which wrote results before, is run again and every call ends in
  `provider_error` or `llm_unavailable`
- **THEN** the command exits 2 with `provider_failing`, and the earlier files are unchanged

#### Scenario: One excerpt the provider always refuses

- **WHEN** every repeat of the baseline's pair for one recording ends in `provider_error` and the next pair is tagged
- **THEN** that pair is labelled `failed`, the run goes on and writes both files, and the command exits 1

#### Scenario: One recording the provider refuses for every model

- **WHEN** every call of every model's pair for one recording ends in `provider_error` and the next recording is tagged
- **THEN** that recording's pairs are labelled `failed`, the run goes on and writes both files, and the command exits 1

#### Scenario: Credentials rejected

- **WHEN** the first model call fails with `LlmAuthError`
- **THEN** the command exits 2 with `llm_auth_failed` and writes neither output file

#### Scenario: Classifier schema changed

- **WHEN** a reviewed suggestion's classifier version has `schema_version` 0 while the current schema is 1
- **THEN** the command exits 2 with `schema_version_changed` before any model call

### Requirement: Repeats and the tagger noise floor

Each `(model, recording)` pair SHALL be tagged `--repeats` times (default 3). The baseline's repeats SHALL give the **noise
floor**, which has two parts:

- how often the baseline's repeats disagree with each other;
- how often they disagree with the original stored suggestion.

A model's label for a recording SHALL be the majority over its successful repeats: a label that more than half of the repeats
that succeeded gave (user, 2026-12-05), since a failed repeat is an outage, not evidence about the transcript. A failed repeat
gives no label, and each pair records how many of its repeats failed. With no majority, the label is `split`. A pair whose repeats all failed has the
label `failed`: it counts in the failure counts and is left out of the figures and the noise floor, so an outage is not read as
disagreement. With `--repeats 1` the repeat disagreement is null, not zero.

#### Scenario: Noise floor reported

- **WHEN** the baseline's three repeats on one recording give Journal, Journal and Article
- **THEN** that recording counts towards the baseline's repeat disagreement
- **AND** the baseline's label for it is Journal

#### Scenario: No majority

- **WHEN** a model's three repeats give three different categories
- **THEN** its label for that recording is `split`, which never matches the target

#### Scenario: Majority despite a failed repeat

- **WHEN** a model's three repeats give Journal, Journal and `invalid_output`, or with `--repeats 2` give Journal and
  `llm_unavailable`
- **THEN** its label is Journal, and the pair records one failed repeat

#### Scenario: Every repeat failed

- **WHEN** all three repeats of a candidate on one recording end in `llm_unavailable`
- **THEN** its label for that recording is `failed`, and the recording is left out of that candidate's figures

#### Scenario: Single repeat

- **WHEN** `vi compare tag` runs with `--repeats 1`
- **THEN** the baseline's repeat disagreement is null and its disagreement with the stored suggestion is still computed

### Requirement: Tag-agreement results

`vi compare tag` SHALL write `comparisons/<run_id>/tags.jsonl`, one line per `(model, recording, repeat)`. Each line SHALL hold:

- the category id and version;
- the confidence and the bucket;
- whether a new category was proposed;
- the repair attempts and the token counts.

It SHALL hold no excerpt and no rationale.

It SHALL also write `comparisons/<run_id>/tags-summary.json` (user, 2026-12-05), text-free, with:

- per recording: the eligibility or the skip reason, the target (category id and version, or "proposes a new category"), the
  review action and method, and each model's majority label;
- per model and pair: the counts of tagged, skipped and failed pairs and repeats, and the token totals;
- the figures below and the noise floor, computed by `vi compare tag`, so the report (8.1) reads them and does not recompute
  them;
- `tags_sha256`, the sha256 of the `tags.jsonl` it belongs to (`schema_version` 2, design row 83).

Both files are written at the end of the run, each whole (a temporary file, then a rename): `tags.jsonl` first, then
`tags-summary.json`, both texts built before the first rename. A refused or stopped run writes neither. If the summary's
write fails after `tags.jsonl` was replaced, the earlier summary stays and its `tags_sha256` no longer matches the new
`tags.jsonl`, so a reader can tell (an earlier schema 1 summary has no hash to compare); a failure before that leaves both
files as they were. A new run replaces them. The command prints the counts, the call and token totals and the
noise floor.

The figures, for each model:

- the agreement rate with the target labels;
- the number of recordings whose label differs from the baseline's;
- the mean confidence given to the target category;
- the same figures split by review method (`single` or `bulk`).

The agreement rate counts a recording whose label is `split` as a disagreement. Each figure block names the number of recordings
it was computed over, since a pair without a hypothesis or with every repeat failed drops out of that model's figures only; a
figure with no recording to compute it over is null. The confidence given to the target is the
confidence of the target category as best or alternative, 0 when the model lists neither; `accept_new` targets have no target
category and are left out of that mean. The report SHALL show the figures next to the noise floor. The figures are information only and do not change the decision rule.

#### Scenario: Results are text-free

- **WHEN** `vi compare tag` has completed
- **THEN** `tags.jsonl` contains ids, numbers and enum values only

#### Scenario: Summary figures

- **WHEN** two eligible recordings, one reviewed `single` and one `bulk`, are tagged by the baseline and one candidate, and the
  candidate's label matches the target on the `single` one only
- **THEN** `tags-summary.json` gives the candidate an agreement rate of 0.5, 1.0 for `single` and 0.0 for `bulk`, and counts one
  recording whose label differs from the baseline's when the baseline matched both

#### Scenario: Interrupted run keeps the earlier files

- **WHEN** a second `vi compare tag` on the same run raises partway through, before it writes
- **THEN** `tags.jsonl` and `tags-summary.json` from the first run are unchanged and no temporary file is left

#### Scenario: Summary write fails

- **WHEN** a second `vi compare tag` writes its `tags.jsonl` and then fails to write `tags-summary.json`
- **THEN** the command exits 2 saying that `tags-summary.json` was not updated, the first run's summary is unchanged, its
  `tags_sha256` does not match the new `tags.jsonl`, and no temporary file is left

#### Scenario: Difference within the noise floor

- **WHEN** a candidate's agreement rate differs from the baseline's by less than the baseline's repeat disagreement rate
- **THEN** the report says that the difference is within the tagger's noise

### Requirement: Tag dry run

`vi compare tag --dry-run` (user, 2026-12-05) SHALL read the run files and the database as a real run does, print the eligible
recordings, the skipped recordings and pairs by reason, and the number of model calls a real run would make (eligible pairs times
`--repeats`, before repairs). It SHALL build no chat model, make no model call and write no file. It exits 0, or 2 on the
refusals of a real run that come before a model call, including a classifier version whose provider the chat-model factory does
not support.

#### Scenario: Dry run counts the calls

- **WHEN** `vi compare tag --dry-run` runs on a run with 6 models and 20 recordings, of which 18 are eligible and 2 have no input
  hash
- **THEN** it prints 18 eligible, 2 `no_input_hash` and 324 planned calls for 3 repeats
- **AND** no chat model is built, and `tags.jsonl` and `tags-summary.json` do not exist afterwards

#### Scenario: Dry run without an API key

- **WHEN** `ANTHROPIC_API_KEY` is not set and `vi compare tag --dry-run` runs
- **THEN** it completes and exits 0

### Requirement: Pipeline signals per transcript model

`vi compare signals <run_id>` SHALL read the database and write `comparisons/<run_id>/signals.json`. The file SHALL be text-free and
grouped by production transcript (`model_name`, `model_version`). Transcripts whose `engine` or `model_name` is `fake` SHALL be
left out. For each group it SHALL record:

- **Transcription:** the number of transcripts, the transcription failure rate, and the median and 90th-percentile real-time
  factor.
- **Tagging:** the bucket shares, the mean confidence, and the share of suggestions with at least one repair.
- **Review:** the override rate, which is the share of `change` and `reject_new` among non-discard reviews, split by bucket and by
  method; the share of reviews with `transcript_issue`; and the discard rate. Reviews with `undone_at` set (a discard that was undone) SHALL NOT count in the discard rate or the
  override rate.

How the rows are counted:

- A transcript counts when its status is `done`, `superseded` or `failed`; the failure rate is the share of `failed`. A
  `running` transcript does not count. The real-time factor figures use the rows with a non-null `rtf`, and are null when none
  has one.
- A suggestion and its reviews belong to the group of the transcript the suggestion was made from (`tag_suggestions.transcript_id`).
- Transcripts with a null `model_name` form no group; their count is given once, outside the groups.
- The run folder (`sample.json`) must exist: `run_not_found`, exit 2, otherwise. `signals.json` is written whole (a temporary
  file, then a rename), and a new run replaces it.

The report SHALL include the latest `signals.json` of its run, every group shown (design row 86).

#### Scenario: One production model so far

- **WHEN** every transcript was made by `parakeet-tdt-0.6b-v3-int8`
- **THEN** `signals.json` has one group with all the figures above

#### Scenario: Before and after a switch

- **WHEN** a later change has re-transcribed some recordings with a different production model and `vi compare signals` is run again
- **THEN** `signals.json` has one group per model version, so the figures can be compared before and after the switch

#### Scenario: Undone discard

- **WHEN** a discard review has `undone_at` set
- **THEN** it does not count towards the group's discard rate

#### Scenario: Fake transcripts excluded

- **WHEN** some transcripts were made by the fake engine with model name `fake`
- **THEN** they form no group in `signals.json` and none of their figures appear

#### Scenario: Re-transcribed recording

- **WHEN** a recording's version 1 transcript (model A, now `superseded`) has a reviewed suggestion, and its version 2
  transcript (model B, `done`) has a pending suggestion
- **THEN** the review counts in model A's group, and both groups count one transcript and one suggestion

#### Scenario: Undone review in the override rate

- **WHEN** a group has one `change` review, one `accept` review and one `discard` review with `undone_at` set
- **THEN** its override rate is 0.5 and its discard rate is 0.0

#### Scenario: Run folder missing

- **WHEN** `vi compare signals` names a run with no `comparisons/<run_id>/sample.json`
- **THEN** it exits 2 with `run_not_found` and writes nothing

#### Scenario: Group without reviews

- **WHEN** a model version has transcripts but no reviews yet
- **THEN** its group has the transcription and tagging figures, and the review rates are null, not zero

#### Scenario: Signals are text-free

- **WHEN** `signals.json` is written
- **THEN** it contains no transcript text, reviewer note, category name or description, only ids, counts and rates

