## Why

`add-voiceintake-initial-scope` names files by recording ID on the device, in `raw-data/` and in `transcriptions/`. The database and
`raw-data/manifest.csv` are the only maps back to the original names, and the database also holds every transcript version, suggestion,
review and category history. The initial scope documents `pg_dump` but does not schedule it (round-4 Q2, option (a)). This change adds
the scheduled backup the user chose to defer (option (b)).

## What Changes

- A `db-backup` Compose service that runs `pg_dump` nightly into `./backups/voiceintake-<date>.sql.gz` and keeps the last
  `BACKUP_KEEP` (default 14) files.
- A `vi db-backup` CLI command for an on-demand dump, and a documented restore procedure.
- A status-page notice when the last backup is older than 48 hours.

## Capabilities

### New Capabilities

- `db-backup`: scheduled and on-demand database dumps with retention and a restore procedure.

### Modified Capabilities

- `platform-runtime`: adds the `db-backup` service and `BACKUP_KEEP` / `BACKUP_SCHEDULE` config keys.
- `pipeline-status`: adds the stale-backup notice.

## Impact

- New Compose service and a `backups/` bind mount (git-ignored).
- Depends on `add-voiceintake-initial-scope` milestone 1 being implemented.
