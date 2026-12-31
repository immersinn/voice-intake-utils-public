# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from voiceintake.stt.audio import decode_audio
from voiceintake.stt.engine import DecodeError


def write_wav(path: Path, seconds: float, rate: int) -> None:
    t = np.arange(int(seconds * rate)) / rate
    data = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(data.tobytes())


@pytest.mark.parametrize("rate", [16000, 44100])
def test_decode_resamples_to_16k_mono_float32(tmp_path: Path, rate: int) -> None:
    path = tmp_path / "tone.wav"
    write_wav(path, 1.5, rate)
    samples = decode_audio(path)
    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert abs(len(samples) - 24000) < 200
    assert 0.1 < float(np.abs(samples).max()) < 0.5


def test_corrupt_file_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.wav"
    path.write_bytes(np.random.default_rng(1).bytes(4096))
    with pytest.raises(DecodeError):
        decode_audio(path)


def test_truncated_file_raises_or_decodes_partial(tmp_path: Path) -> None:
    path = tmp_path / "cut.wav"
    write_wav(path, 1.0, 16000)
    path.write_bytes(path.read_bytes()[:30])
    with pytest.raises(DecodeError):
        decode_audio(path)


def test_empty_file_raises(tmp_path: Path) -> None:
    path = tmp_path / "empty.wav"
    path.write_bytes(b"")
    with pytest.raises(DecodeError):
        decode_audio(path)


def test_missing_file_is_os_error_not_decode_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        decode_audio(tmp_path / "nope.wav")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_unreadable_file_is_permission_error(tmp_path: Path) -> None:
    path = tmp_path / "locked.wav"
    write_wav(path, 0.5, 16000)
    path.chmod(0)
    try:
        with pytest.raises(PermissionError):
            decode_audio(path)
    finally:
        path.chmod(0o600)


def test_zero_samples_raises(tmp_path: Path) -> None:
    path = tmp_path / "silent.wav"
    write_wav(path, 0.0, 16000)
    with pytest.raises(DecodeError):
        decode_audio(path)


def test_filesystem_error_while_decoding_stays_os_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe read succeeds, then the mount fails mid-decode: retryable io_error, not a permanent decode_error."""
    import errno

    from voiceintake.stt import audio

    path = tmp_path / "ok.wav"
    write_wav(path, 0.5, 16000)

    def eio(_path: Path, _rate: int) -> list[np.ndarray]:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(audio, "_decode_chunks", eio)
    with pytest.raises(OSError) as info:
        decode_audio(path)
    assert not isinstance(info.value, DecodeError)
    assert info.value.errno == errno.EIO


def test_codec_error_while_decoding_is_decode_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import av.error

    from voiceintake.stt import audio

    path = tmp_path / "ok.wav"
    write_wav(path, 0.5, 16000)

    def invalid(_path: Path, _rate: int) -> list[np.ndarray]:
        raise av.error.InvalidDataError(-1094995529, "Invalid data found when processing input")

    monkeypatch.setattr(audio, "_decode_chunks", invalid)
    with pytest.raises(DecodeError):
        decode_audio(path)
