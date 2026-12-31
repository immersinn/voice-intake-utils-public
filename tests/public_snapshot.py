# SPDX-License-Identifier: AGPL-3.0-or-later
"""Is this checkout the public copy? `deploy/publish/build_snapshot.py` writes the marker into every snapshot."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IN_PUBLIC_SNAPSHOT = (ROOT / ".public-snapshot").exists()
