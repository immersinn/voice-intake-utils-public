## MODIFIED Requirements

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
