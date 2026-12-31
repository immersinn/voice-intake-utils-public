# public-snapshot Specification

## Purpose
Publish reviewed snapshots of `main` to a public repository: only allowlisted, checked files, with the workflow files visible and never running there. Created by the change `publish-public-snapshot` (archived 2026-12-31).
## Requirements
### Requirement: Only allowlisted files are published
Besides the marker `.public-snapshot`, the snapshot SHALL hold exactly the files of one commit that match an include pattern and
no exclude pattern of `deploy/publish/manifest.txt`. An exclude SHALL win over every include, whatever the order. File contents SHALL come from the
commit, never from the working tree. The recordings, `raw-data/manifest.csv`, UAT question files (`uat-*.md`), the pasted agent conversation and
`plans/` SHALL be excluded.

#### Scenario: Included and excluded files
- **WHEN** the manifest holds `tests/**` and `!tests/fixtures/audio/**`
- **THEN** `tests/test_cli.py` is in the snapshot and `tests/fixtures/audio/a.mp3` is not

#### Scenario: Unlisted path
- **WHEN** a commit adds `notes/idea.md` and no pattern matches it
- **THEN** the file is not in the snapshot, and the build lists it as not published

#### Scenario: Exclude before include
- **WHEN** `!docs/private.md` stands above `docs/**`
- **THEN** `docs/private.md` is not in the snapshot

#### Scenario: Uncommitted edits
- **WHEN** the working tree has an edited `README.md` and an untracked `docs/draft.md`
- **THEN** the snapshot has the committed `README.md` and no `docs/draft.md`

#### Scenario: Pattern that matches nothing
- **WHEN** an include or an exclude pattern matches no file of the commit, for example after a rename
- **THEN** the build fails and names the pattern

#### Scenario: No active change
- **WHEN** every change is archived, so the includes marked `?` for active changes match nothing
- **THEN** the build succeeds; an exclude marked `?` still fails it

#### Scenario: Real manifest protects the private files
- **WHEN** the snapshot is built from this repository
- **THEN** it holds no `*.mp3`, no `raw-data/manifest.csv` and nothing from a `questions/` or `reviews/` folder, and it holds every file in `.github/workflows/`

### Requirement: Unsafe content blocks the snapshot
The build SHALL fail, naming the file and the rule and never printing the matched text, when a selected file is a symlink or
submodule, is a `.env` file other than `.env.example`, has binary content, is larger than 1 MiB, holds an absolute home-directory path of a real user, or holds an email
address other than a no-reply address, an example domain or the address in `NOTICE`. A failed build SHALL leave no snapshot.

#### Scenario: Renamed recording
- **WHEN** an audio file is committed as `docs/clip.txt`
- **THEN** the build fails with `docs/clip.txt: binary content`

#### Scenario: Symlink
- **WHEN** a selected path is a symlink to `../.env`
- **THEN** the build fails with a symlink finding and the target is not read

#### Scenario: Line break in a file name
- **WHEN** a selected file's name holds a line break or another control character
- **THEN** the build fails, so that no file can hide from the secrets scan that reads the file list line by line

#### Scenario: Home paths
- **WHEN** a selected file holds a Linux, macOS or Windows home path of a real user
- **THEN** the build fails; the placeholders used in tests and the dev container's `vscode` user are accepted

#### Scenario: Unknown email address
- **WHEN** a selected file holds an address that is not in `NOTICE`
- **THEN** the build fails and the message does not contain the address

#### Scenario: Secret
- **WHEN** gitleaks, with its default rules and none of the repository's exceptions, finds a credential in the snapshot folder
- **THEN** the run stops before anything is pushed

#### Scenario: Secret in a file the scanner skips by name
- **WHEN** a selected `package-lock.json`, SVG or scanner config holds a credential
- **THEN** the run stops too, and names the file and the rule without the matched text

#### Scenario: Several problems
- **WHEN** three files each break a rule
- **THEN** one run lists all three, exits 1 and leaves no output folder

#### Scenario: New kind of planning file
- **WHEN** a change gains a planning file of a kind the manifest does not name, such as `notes.md`
- **THEN** the build succeeds, leaves it out and names it in `not-published.txt`

#### Scenario: UAT file under another name
- **WHEN** a UAT file is saved under a name the manifest publishes, such as a change's `README.md`
- **THEN** the build fails and names the file, because its title is a UAT title

#### Scenario: Pull request that would block publishing
- **WHEN** a ready pull request, planning-only or not, adds a file the snapshot build or its secrets scan refuses
- **THEN** its required `secrets` check fails, and no other job has to run for that

### Requirement: Links do not lead to unpublished files
The build SHALL fail when a relative Markdown link in a published file points to a file or folder that exists in the commit but
not in the snapshot. In `openspec/changes/archive/` such links SHALL be listed, not refused, because archived records are not
edited.

#### Scenario: README links to an excluded file
- **WHEN** `README.md` links to `plans/phase1-3-plan.md`
- **THEN** the build fails and names both files

#### Scenario: Archived record
- **WHEN** an archived gate record links to its excluded UAT file
- **THEN** the build succeeds and lists the link

### Requirement: Publishing is deliberate and only from main
The workflow SHALL push only from the current head of `main` in the private repository. A manual run SHALL be a dry run unless
`publish` is chosen. A merge to `main` SHALL publish only while the repository variable `PUBLISH_ON_MERGE` is `true`. Each publish
SHALL be one new commit, never a force push, authored by the GitHub Actions bot with a no-reply address and naming the source by
short SHA. The snapshot's file list SHALL be kept as a run artifact.

#### Scenario: Dry run
- **WHEN** the workflow is started by hand with the default input
- **THEN** the snapshot is built, scanned and uploaded, and nothing is pushed

#### Scenario: Merge while automatic publishing is off
- **WHEN** a pull request is merged and `PUBLISH_ON_MERGE` is unset
- **THEN** the job is skipped

#### Scenario: Started from another branch
- **WHEN** the workflow is started with `publish` on a branch other than `main`
- **THEN** GitHub refuses the environment that holds the deploy key, and nothing is pushed

#### Scenario: Older run repeated
- **WHEN** a run for a commit that is no longer the head of `main` is started again
- **THEN** it fails and the public repository is unchanged

#### Scenario: File removed since the last publish
- **WHEN** a published file is no longer selected
- **THEN** the next publish deletes it from the public tree

#### Scenario: Nothing changed
- **WHEN** the snapshot equals the public tree
- **THEN** no commit is made and the run succeeds

#### Scenario: Workflow in a fork or in the public copy
- **WHEN** `publish-public.yml` is started in a repository other than the private one
- **THEN** its job is skipped

### Requirement: Workflows never run in the public repository
GitHub Actions SHALL be disabled in the public repository's settings before its first push. The workflow files SHALL be published
unchanged. Before each push the publish run SHALL check that the public repository has no workflow run, and SHALL fail when it has
one or when the count cannot be read.

#### Scenario: Someone turned Actions on
- **WHEN** the public repository reports one workflow run
- **THEN** the publish fails before pushing and says to turn Actions off

#### Scenario: Count unreadable
- **WHEN** the request for the run count fails or returns no number
- **THEN** the publish fails before pushing

### Requirement: The snapshot stands on its own
A clone of the public repository SHALL be usable without the private files: tests that need a real recording skip and name the
missing file, and scripts that need one stop with a message before starting a stack. `raw-data/manifest.example.csv` SHALL have
the columns of the real manifest and only invented rows.

#### Scenario: Tests without the recordings
- **WHEN** the unit suite runs in a snapshot
- **THEN** it passes, and the real-audio tests are skipped with the missing path as the reason

#### Scenario: Recording missing in the private repository
- **WHEN** a committed recording is missing and there is no `.public-snapshot` marker
- **THEN** the real-audio tests fail instead of skipping

#### Scenario: Example manifest drifts
- **WHEN** a column is added to the manifest writer and not to the example
- **THEN** a test fails

