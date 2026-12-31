# ADR-0012: device_id falls back to the volume label inside containers

- Status: Accepted (2026-11-15) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: M1 implementation
- Context: The transfer CLI records the recorder's vfat volume serial (`lsblk -o UUID` on the mount source from `/proc/self/mountinfo`) as `device_id` on `transfer_runs`, and `device_id` seeds the Postgres advisory lock `pg_try_advisory_lock(hashtext(device_id))` that allows one run per device. The production path runs the CLI inside the `cli` Compose service (started by the `voiceintake-transfer.service` host unit), where the block device and `lsblk` are usually unavailable, so the serial cannot be read.
- Decision: When the serial cannot be read, `read_device_id` uses the volume label (`IC RECORDER`) as `device_id` and logs at WARNING "device serial unavailable, using the label as device_id". This is accepted as normal behaviour for containerised runs. One recorder is in scope. The escape hatch, not implemented, is to read the serial on the host (udev or `lsblk` in the unit) and pass it in through an environment variable or a `--device-id` flag.
- Consequences:
  - Every containerised run records `device_id = IC RECORDER`; the WARNING appears on each run and is expected (runbook troubleshooting).
  - Two recorders with the same label would share one `device_id` and one advisory lock, so their runs would be serialised and indistinguishable in `transfer_runs`. Not a correctness problem for the single device in scope.
  - No change to the container image, Compose service or host unit (no privileged device access is granted to `cli`).
- Alternatives considered:
  - Pass the serial in from the host unit: correct for several recorders, but needs a new env var or flag and host-side lookup; deferred until a second recorder exists.
  - Give the `cli` container access to the block device: widens container privileges for a lookup that is only a convenience.
  - Fail the run when the serial is unreadable: would break the production path, which always runs in the container.
