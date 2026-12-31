# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reference-free comparison of transcription models (change `compare-transcription-models`, design D1).

An offline, file-based tool: it reads `raw-data/` and `transcriptions/` and writes only under `comparisons/`. Modules
that the `cli` service imports (`sample`, later `tag` and `signals`) must not import the `compare` extra; the heavy
libraries are imported only inside the engine adapters, through `importlib`, when a model is loaded.
"""
