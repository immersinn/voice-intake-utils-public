## Why

The M4 security review of `add-voiceintake-initial-scope` (`docs/security.md`, finding F6) dropped every container's Linux
capabilities and turned on `no-new-privileges`, but the root filesystems stay writable. A compromised process could change the
image's own files. The user moved the rest of F6 out of M4 (round 13 Q2: "if we really think we need this, we can create a new
openspec stub for this work. Details will be filled out at time of work"). This is that stub; the proposal, design and tasks are
written when it is picked up.

## What Changes

- `read_only: true` on every Compose service in `deploy/compose.yaml`.
- `tmpfs` or named volumes for the paths that must stay writable, each found and tested. Known so far: the worker's `/tmp`
  liveness file, PyAV temporary files, the STT model cache, Caddy's `/data` and `/config`, and Postgres's runtime folders.
- Possibly `pids_limit` and memory limits, decided when the change is written.

## Capabilities

### New Capabilities

- None expected.

### Modified Capabilities

- `platform-runtime`: the container hardening requirements.

## Impact

- `deploy/compose.yaml`, maybe the Dockerfiles; `docs/security.md` (F6) and `docs/architecture/physical.md`.
- Every throwaway stack (`deploy/throwaway-stack.sh`) and the CI `e2e` job exercise it, so a missed writable path shows up there
  first.
- Depends on `add-voiceintake-initial-scope` being merged.
