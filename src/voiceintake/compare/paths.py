# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the comparison reads and writes (design D4, D6).

The comparisons root sits next to the data folders: `<parent of RAW_DATA_DIR>/comparisons`, which is
`/app/comparisons` in the `compare` and `cli` containers and `<repo>/comparisons` on the host. It is not a setting
(COMPARE_THREADS is the change's one new setting). The model cache is `HF_HOME` (the `compare-model-cache` volume in the
`compare` service).
"""

import os
from pathlib import Path

COMPARISONS_DIRNAME = "comparisons"
SAMPLE_FILE = "sample.json"
MANIFEST_FILE = "run.json"
HYP_DIRNAME = "hyp"


def comparisons_root(raw_data_dir: str | Path) -> Path:
    """The comparisons root for an install whose recordings live in `raw_data_dir`."""
    return Path(raw_data_dir).resolve().parent / COMPARISONS_DIRNAME


def run_dir(root: Path, run_id: str) -> Path:
    return root / run_id


def hyp_path(root: Path, run_id: str, model_key: str, recording_id: str) -> Path:
    return root / run_id / HYP_DIRNAME / model_key / f"{recording_id}.json"


def checked_run_dir(root: Path, run_id: str) -> Path | None:
    """The run folder when it resolves to a direct child of the resolved comparisons root, else None.

    A link at `comparisons/<run_id>` leading out of the root (or to another folder) would redirect every read and write
    of the run; a link that stays a direct child of the root (a run folder under another name) is accepted.
    """
    try:
        resolved = run_dir(root, run_id).resolve()
        return run_dir(root, run_id) if resolved.parent == root.resolve() else None
    except OSError, ValueError, RuntimeError:  # a NUL byte or a link loop
        return None


def _resolved_model_dir(run: Path, model_key: str) -> Path | None:
    """The resolved `hyp/<model_key>/` when `hyp/` and the model folder are the run's own, not linked elsewhere.

    `hyp/` is compared with the resolved run folder, not with itself resolved, so a `hyp/` linked to another run's
    `hyp/` is caught too.
    """
    resolved_run = run.resolve()
    hyp = (run / HYP_DIRNAME).resolve()
    if hyp != resolved_run / HYP_DIRNAME:
        return None
    model_dir = (run / HYP_DIRNAME / model_key).resolve()
    return model_dir if model_dir == hyp / model_key else None  # its own name: a link to a sibling model fails too


def hyp_dirs_inside(run: Path, model_keys: list[str]) -> bool:
    """True when `hyp/` and each `hyp/<key>/` are this run's own folders (nothing linked elsewhere); safe to write."""
    try:
        return all(_resolved_model_dir(run, key) is not None for key in model_keys)
    except OSError, ValueError, RuntimeError:
        return False


def checked_hyp_path(run: Path, model_key: str, recording_id: str) -> Path | None:
    """The hypothesis file of one pair when it resolves inside this run's `hyp/<model_key>/`, else None.

    The check is on resolved paths, so a `hyp/` or a model folder linked to another run's is not read. A link that
    stays inside the model's own folder is accepted.
    """
    try:
        model_dir = _resolved_model_dir(run, model_key)
        path = hyp_path(run.parent, run.name, model_key, recording_id).resolve()
        if model_dir is None or not path.is_relative_to(model_dir):
            return None
        return path
    except OSError, ValueError, RuntimeError:
        return None


def model_cache_root() -> Path:
    """The compare model cache: `HF_HOME` when set (the compare service sets it), else huggingface-hub's default."""
    hf_home = os.environ.get("HF_HOME")
    return Path(hf_home) if hf_home else Path.home() / ".cache" / "huggingface"
