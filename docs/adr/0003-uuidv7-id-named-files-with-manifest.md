# ADR-0003: UUIDv7 ID-named files everywhere with a manifest

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 3 (resolved decisions 6, 10, 11) and 4 Q2 (resolved 16)
- Context: Recorder files are named `YYMMDD_HHMM.mp3` and names can collide across folders or devices. The user wanted one unambiguous name in the device `ARCHIVE/`, `raw-data/` and `transcriptions/`, while still being able to recover original names if the database is lost.
- Decision: Each recording gets a UUIDv7 `recordings.id`, generated in Python (`uuid.uuid7()`, Python 3.14) before the copy. Files are named `<recording_id>.<ext>` in `raw-data/`, flat `ARCHIVE/` on the device (`__dup<N>` only for repeat copies of the same content) and `transcriptions/`. Original name and device path live in the DB and in transcript front matter; `raw-data/manifest.csv` is rewritten after every run and backfill, and `vi archive-map [--csv]` prints the mapping. Other tables use PostgreSQL 18 `uuidv7()`.
- Consequences:
  - No name collisions; IDs are time-ordered so files sort by ingestion time.
  - Browsing folders no longer shows original names; the DB and manifest are the map (recording detail page shows both).
  - The manifest must be kept current and the DB dumped (`pg_dump`); scheduled backups are the follow-up change `add-db-backup`.
  - If the 3.14 stdlib `uuid7()` ever regresses, fall back to the `uuid6` package.
- Alternatives considered:
  - Keeping original names in `raw-data/` and `ARCHIVE/`: ambiguous for same-named files.
  - Original name plus ID suffix for the archive name: user chose pure ID (round 3).
  - Per-category folders on the device archive: flat layout chosen, original path stored in the DB.
