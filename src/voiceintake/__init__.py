# SPDX-License-Identifier: AGPL-3.0-or-later
"""VoiceIntake."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("voiceintake")
except PackageNotFoundError:  # pragma: no cover -- only when the package is not installed; the test env installs it
    __version__ = "0.0.1"

__all__ = ["__version__"]
