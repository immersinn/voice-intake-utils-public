## Why

VoiceIntake has backups and a restore procedure for the database (runbook, "Backups and restore"), but no disaster-recovery
process. The database, `raw-data/`, `transcriptions/` and the code that matches the database's migration head have to come
back from the same moment, and nothing documents or tests that together. The one rollback written down so far is specific to
a single event: the model switch of `adopt-fluid-speech-pro` restores its own pre-switch snapshot (its runbook section,
step 7). While reviewing that step the user asked for a general process (2026-12-14).

## What Changes

To be settled when the change is planned; the starting points:

- **What is backed up together:** the database dump, `raw-data/` (with `manifest.csv`), `transcriptions/` (with
  `_superseded/`) and the commit the stack runs. `.env` holds secrets and stays the user's own copy.
- **Restore procedure:** the order (code, database, files), the checks that they match (migration head, recording ids
  against `raw-data/`, transcript paths against `transcriptions/`), and rolling the code back to the commit of the backup.
- **Restore drill:** a scripted restore of a backup on a throwaway stack, with a test, so the procedure is known to work
  before it is needed.
- **Recovery targets:** how much data loss and downtime are acceptable, and whether a copy is kept off the host.

## Capabilities

### New Capabilities

- `disaster-recovery`: consistent backups of database and files, the restore procedure and the restore drill.

### Modified Capabilities

- `platform-runtime`: possibly backup targets and the drill's throwaway project.

## Impact

- Overlaps `add-db-backup` (scheduled database dumps with retention): planning decides whether that change is folded in or
  stays first and separate.
- Related backlog item: the scratch environment that clones the live data into a throwaway stack (`openspec/backlog.md`).
- Docs: the runbook's "Backups and restore" section and the model-switch rollback (step 7 of "Re-transcribing after a model
  change") would point to the DR procedure.
