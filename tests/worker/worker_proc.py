# SPDX-License-Identifier: AGPL-3.0-or-later
"""A worker process for the restart test in `test_real_audio.py`; run it as a script, not under pytest.

Usage: `worker_proc.py {block|finish} ALIVE_FILE MARKER_FILE`

Runs `voiceintake.worker.__main__.run_forever` against the database in `DATABASE_URL`, with the lease, heartbeat and
directories taken from the environment (`JOB_LEASE_S`, `JOB_HEARTBEAT_S`, `TRANSCRIPTS_DIR`, ...). The engine decodes
the real recording with PyAV (`FakeEngine(decode=True)`), touches MARKER_FILE and then either blocks for an hour
(`block`: the test ends the process with SIGKILL, so there is no clean shutdown) or returns normally (`finish`).
SIGTERM stops the loop cleanly and the process exits 0.

The test starts it with the test's temporary directory as the working directory, so `get_settings()` (used by `enqueue`)
finds no `.env` file; the settings built here never read one either.
"""

import sys
import threading
import time
from pathlib import Path

from voiceintake.config import Settings
from voiceintake.stt.engine import TranscriptionResult
from voiceintake.stt.fake import FakeEngine
from voiceintake.worker.__main__ import install_sigterm, run_forever

BLOCK_S = 3600


class MarkingEngine(FakeEngine):
    """Decodes the real file, tells the test it has, then blocks (or not) before returning the scripted result."""

    def __init__(self, marker: Path, *, block: bool) -> None:
        super().__init__(decode=True)
        self.marker = marker
        self.block = block

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        result = super().transcribe(audio_path)
        self.marker.touch()
        if self.block:
            time.sleep(BLOCK_S)
        return result


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in {"block", "finish"}:
        print(__doc__, file=sys.stderr)
        return 2
    mode, alive_file, marker = argv[1], Path(argv[2]), Path(argv[3])
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = MarkingEngine(marker, block=mode == "block")
    stop = threading.Event()
    install_sigterm(stop)
    print(f"worker_proc {mode}: lease={settings.JOB_LEASE_S}s heartbeat={settings.JOB_HEARTBEAT_S}s", flush=True)
    run_forever(
        stop,
        settings=settings,
        alive_file=alive_file,
        interval_s=0.5,  # reaper tick: a restarted worker must notice the dead lease quickly
        idle_s=0.2,
        engine_factory=lambda _settings: engine,
        join_timeout_s=2,
    )
    print(f"worker_proc {mode}: stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
