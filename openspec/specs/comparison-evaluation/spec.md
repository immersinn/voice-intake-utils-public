# comparison-evaluation Specification

## Purpose
Compare the transcription models without reference transcripts: normalize and align their hypotheses, find the spans where they disagree, grade them blind (agent default, user adjudication) and write a report whose decision rule recommends a model. Created by the change `compare-transcription-models` (archived 2026-12-12).

## Requirements
### Requirement: Text normalization for comparison

Hypotheses SHALL be tokenized into words and normalized before they are compared. Normalization uses the Whisper English text
normalizer: lower-casing, removing punctuation, standardizing spelling and numbers, and removing fillers such as "um" and "uh". Each
normalized token SHALL keep a reference to the raw word it came from, so that review files show the raw text. Raw hypotheses SHALL
never be changed.

#### Scenario: Punctuation and casing differences are ignored

- **WHEN** one model writes `OpenSpec, then` and another writes `openspec then`
- **THEN** the normalized tokens are equal and no discrepancy is produced

#### Scenario: Raw text is preserved for display

- **WHEN** a discrepancy span is shown in a review file
- **THEN** each model's text in the span and its context is the model's raw output, with its casing and punctuation

### Requirement: Multi-hypothesis alignment

For each shared segment, every hypothesis SHALL be aligned to the baseline by minimum edit distance over normalized tokens. The
alignments SHALL be merged into one column sequence, in which every model has a token or a gap in each column.

- Words inserted relative to the baseline go in insertion columns.
- When several candidates insert words between the same two baseline tokens, they share those insertion columns in order: the k-th
  inserted word of each candidate goes in the k-th insertion column.

Alignment SHALL be deterministic.

#### Scenario: Deletion relative to the baseline

- **WHEN** the baseline has `push the branch` and a candidate has `push branch`
- **THEN** the column for `the` holds a gap for that candidate

#### Scenario: Insertion relative to the baseline

- **WHEN** a candidate has `push the new branch` and every other model has `push the branch`
- **THEN** a column for `new` exists, holding a token for that candidate and a gap for the others

#### Scenario: Two candidates insert at the same place

- **WHEN** after the baseline's `push the` one candidate inserts `new` and another inserts `old`
- **THEN** both words go in the same insertion column, and the other models hold a gap there

#### Scenario: Same input, same alignment

- **WHEN** alignment is run twice on the same run
- **THEN** both outputs are byte-identical

### Requirement: Discrepancy spans

A discrepancy span SHALL be a maximal run of columns in which the models do not all agree. Two spans separated by at most two
unanimous columns SHALL be merged into one. Each span SHALL get a stable id `<recording_id>:<segment>:<n>`, its time range from word
timestamps (or from the segment bounds when a model gives none), and exactly one class:

| Class | Rule | Review |
| --- | --- | --- |
| `formatting` | The span texts are equal after full-string normalization, for example number words against digits or a split compound. | Auto-resolved, not graded |
| `filler` | The span differs only in filler or hesitation tokens, or in the two-word discourse fillers `you know` and `I mean`. | Auto-resolved, not graded |
| `minor` | The span differs only by one function word (from a fixed stop-word list) or by a contraction. | Graded in a batch table |
| `material` | Anything else, including a missing or extra content word, a substituted content word, or a whole segment empty in some models. | Graded individually |

A span SHALL also be tagged `domain_term` when any model's text in it matches a glossary entry (exact or fuzzy). It SHALL be tagged
`hallucination_suspect` when exactly one model has non-empty text and every other model has a gap, unless the span is `formatting` or `filler`.

#### Scenario: A lone discourse filler

- **WHEN** one model alone writes `you know` where every other model has a gap
- **THEN** the span is classed `filler` and carries no `hallucination_suspect` tag

#### Scenario: Number formatting is auto-resolved

- **WHEN** one model writes `twenty five` and another writes `25`
- **THEN** the span is classed `formatting` and does not appear for grading

#### Scenario: A written-out number against digits

- **WHEN** one model writes `one hundred notes` and the others write `100 notes`
- **THEN** the span is classed `formatting`, although per-word normalization leaves only `one` different
- **AND** it carries no `hallucination_suspect` tag

#### Scenario: Content-word substitution

- **WHEN** the models write `postgres`, `post grass` and `postgres`
- **THEN** the span is classed `material` and tagged `domain_term`

#### Scenario: Adjacent spans merge

- **WHEN** two disagreements are separated by one unanimous word
- **THEN** they form one span

### Requirement: Reference-free metrics

`vi compare metrics <run_id>` SHALL compute the following, per recording and over the whole run, without any adjudication:

| Metric | Definition |
| --- | --- |
| Pairwise WER matrix | Normalized WER of every model against every other model as reference. |
| Unanimity rate | Share of aligned columns where every model agrees. |
| Leave-one-out majority disagreement | For each model, the share of majority columns where this model differs from the majority, reported per 100 words. Voting rules: each family other than the model's own casts one vote; a family whose members disagree in that column abstains. A column has a majority when at least 2 votes are cast and more than half of the votes cast agree. Columns without a majority are counted as `contested`. |
| Quantization effect | For the int8 and fp32 Parakeet keys: their pairwise WER, and the number of spans in which their normalized texts differ from each other (casing, punctuation and fillers do not count). Absent, not zero, when the run does not include `parakeet-tdt-0.6b-v3-fp32`. |
| Span counts | Spans per class and tag, and per 1,000 baseline words. |
| Pathology flags | Per model, counted per segment and kind: segments that are empty in one model but not in the others; repeated n-gram loops (a 3-gram of raw tokens repeated at least 3 times in a segment, where raw tokens are the whitespace-split words, lower-cased, with punctuation trimmed from their ends, fillers kept, and a token that is only punctuation kept as it is); repeated-character runs (one non-space character repeated at least a fixed number of times in a row, a constant set from the first real run); segments whose word count is under 50 % or over 150 % of the median across models. |
| Confidence | Mean and lowest-decile `avg_logprob`, and the count of segments with `no_speech_prob` > 0.6, for models that report them. |
| Runtime | Real-time factor and peak memory per model. Information only, not a criterion. |

The output SHALL be written to `comparisons/<run_id>/metrics.json` and SHALL contain no transcript text.

#### Scenario: Same-family models do not vote for each other

- **WHEN** computing the leave-one-out majority for `parakeet-tdt-0.6b-v3-int8`
- **THEN** `parakeet-tdt-0.6b-v3-fp32` and `fluid-speech-pro` cast no vote
- **AND** the Whisper, Qwen3-ASR and Granite families each cast one vote

#### Scenario: A split family abstains

- **WHEN** computing the leave-one-out majority for `whisper-large-v3` on a column where any two of the three Parakeet-family keys differ
- **THEN** the `parakeet` family casts no vote
- **AND** the column has a majority only if the Qwen3-ASR and Granite votes agree; otherwise it is `contested`

#### Scenario: Metrics without adjudication

- **WHEN** candidate transcription is `done` for every pair and no review has been applied
- **THEN** `vi compare metrics` writes `metrics.json` with every metric above
- **AND** the adjudicated metrics are absent rather than zero

#### Scenario: Partial run

- **WHEN** some `(model, recording)` pairs are `failed`
- **THEN** metrics are computed over the recordings where every model is `done`
- **AND** `metrics.json` lists the recordings that were excluded

#### Scenario: Model key that is not a folder name

- **WHEN** `run.json` names a model key such as `../other-run`, `.`, an empty key or one holding a NUL byte
- **THEN** `vi compare metrics` exits 2 with `manifest_invalid`, reads no `hyp/` file and writes nothing (design row 87)

### Requirement: Review files

`vi compare review-files <run_id>` SHALL write one Markdown review file per recording, at
`comparisons/<run_id>/review/<recording_id>.md`. Models SHALL appear under blind labels `a` to `f`, one per model, shuffled per
recording with a seed derived from the run id. The label-to-model key SHALL be stored separately in `comparisons/<run_id>/key.json`.

Each `material` span SHALL get its own section, in this order:

1. A heading with the recording's `original_name`, the segment and span numbers, the time range and the tags. The full span id is
   kept in the data.
2. A table of each label's text inside the span.
3. Each label's span in context, as a list `(a)`, `(b)` and so on. The context is the span marked in bold with the 12 words
   before and after it.
4. The fields `**Agent grade:**`, `**Confidence:**`, `**Severity:**` and `**Rationale:**`.
5. A `**Default:**` line and a blank `**Answer:**` line.

`minor` spans SHALL be listed in one table per recording, with these columns:

- span;
- each label's text;
- `Agent grade`;
- `Confidence`;
- `Clip`;
- `Default`;
- `Answer`.

Generating review files SHALL NOT overwrite a review file that already has a grade or answer filled in.

#### Scenario: Review file layout

- **WHEN** review files are generated for a recording with 5 material and 9 minor spans
- **THEN** the file has 5 span sections in time order and one 9-row minor table
- **AND** no model name appears in the file

#### Scenario: Regeneration keeps grades

- **WHEN** `vi compare review-files` is run again after grades were written
- **THEN** the file is not overwritten
- **AND** the command reports it as skipped, unless `--force` is given

#### Scenario: Audio clip for a low-confidence span

- **WHEN** a span is graded with `**Confidence:** low`, or the user answers it `unsure`
- **THEN** `vi compare clips <run_id>` writes `comparisons/<run_id>/clips/<recording_id>_<seg>_<span>.wav` covering the span with 2 s of padding on
  each side
- **AND** the span's review section links the clip, or its `Clip` column does for a minor span

### Requirement: Agent grading

When the user asks, the coding agent SHALL grade every `material` and `minor` span using only the text in the review file:

- `**Agent grade:**` is one or more labels whose text is judged correct for the context, or `none` when every label is judged wrong.
- `**Confidence:**` is `high`, `medium` or `low`. The agent uses `low` when the text cannot settle the span and the audio is needed.
- `**Severity:**` is `meaning` (the error changes what was said) or `minor`.
- `**Rationale:**` is one or two sentences.
- `**Default:**` is set to the agent grade.

For a `minor` span the agent fills only the `Agent grade`, `Confidence` and `Default` columns. Its severity is always `minor` and it
has no rationale.

The agent SHALL NOT read `key.json` before every review in the run has been applied.

#### Scenario: Grade with rationale

- **WHEN** the agent grades a span where `b` reads `sherpa onnx` and `a` and `c` read `sherpa on its`
- **THEN** the section reads `**Agent grade:** b`, a confidence, `**Severity:** meaning`, a rationale citing the context, and
  `**Default:** (b)`

#### Scenario: Equivalent correct readings

- **WHEN** two labels have different text that is equally correct for the context
- **THEN** the agent grade lists both labels, for example `a, c`

### Requirement: User adjudication

The user SHALL confirm or override each graded span on its `**Answer:**` line, or in the `Answer` column for minor spans. The answer
grammar is:

- blank: accept the default;
- `default`: accept the default, recorded as the user's verdict;
- one or more labels separated by commas;
- `none: <correct text>`;
- `unsure`.

`vi compare apply-review <run_id>` SHALL parse every review file into `comparisons/<run_id>/verdicts.jsonl`. Each verdict SHALL
record the correct labels mapped to model keys, the severity, whether the verdict came from the agent's default or from the user,
and, for a recording whose inputs were checked against `key.json`, `span_sha256`, the fingerprint of the span it judged
(design rows 91 and 92). A recording applied unchecked gets no `span_sha256`.
The command SHALL refuse to apply a file with an ungraded span or an answer that cannot be parsed.

`unsure` answers SHALL get a second pass:

- `apply-review` lists the spans answered `unsure`.
- `vi compare clips` then cuts their clips, and the user may re-answer those spans after listening.
- A span still answered `unsure` after that is `unresolved`.

#### Scenario: Blank answer uses the default

- **WHEN** a span's answer is blank and its default is `(b)`
- **THEN** its verdict marks `b`'s model correct, with `source: agent_default`

#### Scenario: Reviewed default

- **WHEN** a span's answer is `default` and its default is `(b)`
- **THEN** its verdict marks `b`'s model correct, with `source: user`

#### Scenario: User override

- **WHEN** a span's default is `(b)` and the user answers `a`
- **THEN** its verdict marks `a`'s model correct, with `source: user`

#### Scenario: Unparseable answer

- **WHEN** an answer reads `maybe b?`
- **THEN** `apply-review` exits 2, names the file and span id, and writes nothing

#### Scenario: Unsure spans

- **WHEN** a span is still answered `unsure` after its clip was cut and offered
- **THEN** its verdict is `unresolved`
- **AND** it is excluded from the adjudicated error counts and reported as a separate count

### Requirement: Comparison report

`vi compare report <run_id>` SHALL write `comparisons/<run_id>/report.md` with model names unblinded. The report SHALL contain:

- every metric from `metrics.json`;
- **adjudicated errors per 1,000 words** for each model, split into `meaning` and `minor` errors. A model makes an error on a graded
  span when it is not among the correct labels, and the word count is the model's normalized word count;
- the win rate on contested spans. A contested span is a graded span that contains at least one `contested` column. A model's win
  rate is the share of those spans in which it is among the correct labels;
- domain-term accuracy, meaning the share of `domain_term` spans each model got right;
- counts of spans that were auto-resolved, user-overridden and unresolved;
- the agreement rate between agent grades and final verdicts;
- when both are in the run, a quantization section comparing `parakeet-tdt-0.6b-v3-int8` with `parakeet-tdt-0.6b-v3-fp32`:
  their pairwise WER, the spans where only they differ, and their difference in adjudicated errors;
- the tag-agreement section and the pipeline signals (spec `downstream-signals`), every `signals.json` group included (design
  row 86);
- a recommendation reached by the decision rule, with its bootstrap intervals;
- in `report.md` only, an appendix of the spans that decided it: every resolved `meaning` span where the recommended model (or,
  when the baseline is recommended, the candidate with the fewest `meaning` errors) and the baseline differ in correctness, with
  the span id, each model's text and the correct text (design row 86).

The report's own inputs are `metrics.json`, `spans.jsonl` and `verdicts.jsonl`. When one of them is missing or unreadable, names
another run, or disagrees with the others (a verdict for a span that is not a graded span of `spans.jsonl`, a model that is not
in the run, span counts that differ from `metrics.json`, a verdict whose `span_sha256` is not the fingerprint of its span now:
the spans changed since the review, design row 91), `vi compare report` SHALL exit 2, name the file and the command to run
again, and write nothing. A run with no graded spans needs no `verdicts.jsonl` (and no `key.json`): its report is written
(design row 91). A problem with `tags-summary.json` or `signals.json` SHALL give a note in its section instead, and the
report is still written (design row 86). A verdict without `span_sha256` SHALL be read unchecked, and the report header SHALL
say how many recordings have such verdicts (design rows 91 and 92). `vi compare report` writes only `report.md`, and `--aggregate-only` only
`report-aggregate.md`, each whole (a temporary file, then a rename).

`--aggregate-only` SHALL write a text-free copy to `comparisons/<run_id>/report-aggregate.md`. A host-side
`make compare-publish RUN=<run_id> [DEST=<dir>]` SHALL copy that file to `<dir>/<run_id>.md` for committing. `DEST` defaults to
`docs/evaluations/transcription/`; the first run's aggregate stays with the archived change
(`openspec/changes/archive/2026-12-12-compare-transcription-models/results/`).

#### Scenario: Report after adjudication

- **WHEN** `apply-review` has succeeded for every recording in the run
- **THEN** `report.md` lists each model's meaning and minor errors per 1,000 words and the recommendation

#### Scenario: Downstream results missing

- **WHEN** the run has no `tags-summary.json` or no `signals.json`
- **THEN** the report is still written, and the matching section says which command has not been run

#### Scenario: Tag summary out of date

- **WHEN** `tags-summary.json` is schema 2 and its `tags_sha256` does not match the run's `tags.jsonl`
- **THEN** the report is still written, and the tag section says that the summary does not belong to `tags.jsonl` and that
  `vi compare tag` must run again, instead of showing the figures (design row 84)
- **AND** a schema 1 summary, which has no `tags_sha256`, is shown with a note that it could not be checked

#### Scenario: Tag summary from another run

- **WHEN** `tags-summary.json` names another run, has an unknown `schema_version`, or a figure it needs is missing, not a
  number, a bool, NaN or infinite
- **THEN** the report is still written, and the tag section says why the summary was not used instead of showing the figures

#### Scenario: Signals from another run

- **WHEN** `signals.json` names another run or cannot be read
- **THEN** the report is still written, and the signals section says so and names `vi compare signals`

#### Scenario: Every signals group shown

- **WHEN** `signals.json` has a Parakeet group with reviews and a `small.en` group with one transcript and no suggestion
- **THEN** the signals section shows both groups, the `small.en` group with its tagging and review rates as `n/a`

#### Scenario: Core input unusable

- **WHEN** `metrics.json` names another run, or `verdicts.jsonl` holds a verdict for a span id that is not a graded span in
  `spans.jsonl`, or a verdict names a model that is not in the run, or `spans.jsonl`'s span counts differ from `metrics.json`
- **THEN** `vi compare report` exits 2, names the file and the command to run again, and writes neither `report.md` nor
  `report-aggregate.md`

#### Scenario: Nothing to grade

- **WHEN** a run's `spans.jsonl` holds no graded span, and the run has no `verdicts.jsonl` and no `key.json`
- **THEN** `vi compare report` writes `report.md` and exits 0

#### Scenario: Report before adjudication is complete

- **WHEN** some recordings have no applied verdicts
- **THEN** `vi compare report` exits 2 and lists the recordings still to review

#### Scenario: Unresolved spans are counted apart

- **WHEN** a recording has one span still `unresolved` and every other span resolved
- **THEN** the report is written, the unresolved span counts towards no model's errors, and the unresolved count is 1

#### Scenario: Deciding spans in the full report only

- **WHEN** the recommended model is right and the baseline wrong on one `meaning` span
- **THEN** `report.md` lists that span with each model's text and the correct text
- **AND** `report-aggregate.md` has no such appendix

#### Scenario: Aggregate-only report is text-free

- **WHEN** `vi compare report --aggregate-only` is run
- **THEN** the output contains numbers, model keys and span ids only, with no transcript words

### Requirement: Decision rule

The report SHALL recommend the model with the fewest adjudicated `meaning` errors per 1,000 words, with no minimum margin over the
baseline.

- **Ties:** values that are equal when rounded to one decimal SHALL be broken in this order: fewer `minor` errors per 1,000 words,
  then fewer pathology flags, then the baseline if it is among the tied models, then the lower real-time factor.
- **When the baseline wins:** the recommendation SHALL be to keep the production model.
- **Noise:** for each model's `meaning` rate, and for its difference from the baseline, the report SHALL also give a 95 % bootstrap
  interval, resampling recordings 10,000 times with a seed derived from the run id. It SHALL say when the interval of the difference
  includes zero. The intervals are information only and do not change the recommendation.
- **Statement:** the report SHALL state the rule, the numbers it used and its outcome.
- **Adoption:** adopting the recommendation is out of scope for this change. A switch is planned as a follow-up change from the
  report. That change must supersede ADR-0009 (no re-transcription), which leaves re-transcription to this benchmark.

#### Scenario: Candidate has the fewest meaning errors

- **WHEN** the baseline has 10.0 meaning errors per 1,000 words and the best candidate has 9.6
- **THEN** the report recommends that candidate
- **AND** it shows the 0.4 difference with its bootstrap interval

#### Scenario: Baseline has the fewest meaning errors

- **WHEN** no candidate has fewer meaning errors per 1,000 words than the baseline
- **THEN** the report recommends keeping the production model

#### Scenario: Tie broken by minor errors

- **WHEN** two models both round to 8.2 meaning errors per 1,000 words and have 20.1 and 18.4 minor errors
- **THEN** the report recommends the model with 18.4

#### Scenario: Tie broken by pathology flags

- **WHEN** two candidates tie on meaning and minor errors at one decimal, and have 3 and 1 pathology flags
- **THEN** the report recommends the candidate with 1

#### Scenario: Tie involving the baseline

- **WHEN** a candidate ties with the baseline on meaning errors, minor errors and pathology flags
- **THEN** the report recommends keeping the production model

#### Scenario: Tie broken by real-time factor

- **WHEN** two candidates, neither of them the baseline, tie on meaning errors, minor errors and pathology flags, with real-time
  factors 0.9 and 2.1
- **THEN** the report recommends the candidate with 0.9

#### Scenario: Bootstrap intervals are reproducible

- **WHEN** `vi compare report` runs twice on the same run
- **THEN** every bootstrap interval is the same in both reports, and a run with another run id draws other resamples

#### Scenario: Win within noise is flagged

- **WHEN** the recommended model's bootstrap interval of the difference from the baseline includes zero
- **THEN** the report recommends it and says that the difference is within noise

