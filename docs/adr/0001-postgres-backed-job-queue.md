# ADR-0001: Postgres-backed job queue instead of Redis/Celery

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: design (D1); resolved decision 8 (round 4 Q4, stack confirmed)
- Context: VoiceIntake is single-user and low volume, with two job kinds (`transcribe`, `tag`). The stack already needs PostgreSQL, and jobs should be visible on the status page and in SQL.
- Decision: Jobs live in a `jobs` table, claimed with `FOR UPDATE SKIP LOCKED` under a lease. A heartbeat thread extends `lease_until` every `JOB_HEARTBEAT_S`; a reaper requeues only jobs whose lease has really expired, failing the stale `running` transcript first. Retries use `attempts` / `max_attempts` (`JOB_MAX_ATTEMPTS`) with backoff.
- Consequences:
  - No extra service (Redis, broker) to run, secure or back up; job state is queryable and drives the Status page.
  - Enqueueing can share a transaction with the row it concerns.
  - Lease, heartbeat and reaper logic is ours to maintain and test (see the job state machine in `docs/architecture/logical.md`).
  - Not suited to high throughput; acceptable at this volume.
- Alternatives considered:
  - Celery with Redis: too heavy for a single user, adds two services.
  - SQLite as the database (and queue): PostgreSQL was requested and handles a concurrent worker and API better.
