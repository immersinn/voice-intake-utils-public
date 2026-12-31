# ADR-0002: systemd user .path trigger with wait-for-unplug, udev as fallback

- Status: Accepted (2026-11-12), amended 2026-11-16 (round 7 Q1, resolved decision 36): the `.path` unit watches the mount directory `<mount>`, not `<mount>/REC_FILE`, because inotify does not report mounts (udisks creates the directory, then mounts; `REC_FILE` arrives without an event). The service waits up to 30 s for `REC_FILE` before `vi transfer` and keys the unplug wait on the directory. · Supersedes: — · Change: add-voiceintake-initial-scope · Round: review fix (resolved decision 21)
- Context: A transfer must start when the recorder mounts, exactly once per plug-in, from the host because only the host sees udisks' mount at `/run/media/immersinn/IC RECORDER`. systemd re-evaluates `PathExists=` whenever the triggered service deactivates and restarts it while the path exists, so a plain oneshot loops until the start-rate limit fails the path unit.
- Decision (as amended 2026-11-16): A systemd user `.path` unit (`PathExists=<mount>`, the mount directory itself) starts `voiceintake-transfer.service` (`Type=simple`). The service waits up to 30 s for `<mount>/REC_FILE` (poll every `TRIGGER_POLL_S`); when it appears it runs `docker compose run --rm cli vi transfer --device <mount> --trigger auto`, otherwise it logs that the drive is not a recorder. It then waits until the mount directory disappears before exiting. Unplugging re-arms the path unit. (The 2026-11-12 decision watched `<mount>/REC_FILE` and waited for `REC_FILE` to vanish; that missed mount events, see the amendment.) A udev rule (`SYSTEMD_USER_WANTS` on `ID_FS_LABEL=="IC RECORDER"`) is the documented fallback if `.path` proves flaky.
- Consequences:
  - All transfer logic stays in the Python CLI; each trigger starts a fresh container, avoiding stale device mounts.
  - The service stays active while the device is plugged in, which is intentional.
  - Requires host mount propagation (`rslave`); the install script verifies it. Task 4.8 tests no re-fire for an hour while plugged in.
  - The udev fallback fires before udisks mounts, so the service must first wait for the mount point.
- Alternatives considered:
  - Long-running transfer container watching the mount: susceptible to stale mounts on unplug.
  - Host script copying to an `inbox/` folder then calling the API: robust but duplicates copy, verify and archive logic outside Python.
  - udev `RUN+=` program: killed for running too long.
  - Running the CLI natively on the host: splits the runtime.
  - `BindsTo=` the udisks `.mount`: a user-session unit cannot bind to a system-level unit.
