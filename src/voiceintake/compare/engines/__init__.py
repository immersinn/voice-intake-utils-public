# SPDX-License-Identifier: AGPL-3.0-or-later
"""Candidate engines: one adapter per runtime library behind the `CutEngine` protocol (design D5)."""

from voiceintake.compare.engines.base import Cut, CutEngine, CutResult, FakeCutEngine

__all__ = ["Cut", "CutEngine", "CutResult", "FakeCutEngine"]
