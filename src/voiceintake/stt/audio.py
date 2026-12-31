# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audio decoding: any container PyAV can open to mono float32 at a fixed sample rate."""

from pathlib import Path

import av
import numpy as np

from voiceintake.stt.engine import DecodeError

TARGET_RATE = 16000


def decode_audio(path: Path, sample_rate: int = TARGET_RATE) -> np.ndarray:
    """Decode `path` to a mono float32 array at `sample_rate`.

    Raises DecodeError when PyAV cannot decode a readable file or the audio is empty, and OSError (for example
    FileNotFoundError or PermissionError) when the file cannot be opened, so callers can retry it.
    """
    with Path(path).open("rb") as handle:
        handle.read(1)  # surfaces missing, unreadable and directory paths as OSError before PyAV masks them
    try:
        chunks = _decode_chunks(path, sample_rate)
    except OSError:
        # a filesystem failure after the probe (EIO, a vanished mount; PyAV maps errno codes to OSError subclasses):
        # retryable, not a bad file. Codec and format errors (av.error.InvalidDataError and friends) are not OSError.
        raise
    except Exception as exc:  # PyAV raises many unrelated types (av.error.*, ValueError)
        raise DecodeError(f"cannot decode {Path(path).name}: {exc}") from exc
    samples = np.concatenate(chunks).astype(np.float32, copy=False) if chunks else np.empty(0, dtype=np.float32)
    if samples.size == 0:
        raise DecodeError(f"no audio samples decoded from {Path(path).name}")
    return samples


def _decode_chunks(path: Path, sample_rate: int) -> list[np.ndarray]:
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=sample_rate)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    return chunks
