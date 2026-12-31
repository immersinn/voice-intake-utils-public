"""Build the UAT walkthrough fixtures from `notes.json` (task 10.6). Standard library only.

    python tests/fixtures/walkthrough/build.py OUT_DIR

writes, under OUT_DIR:

    device/REC_FILE/<folder>/<YYMMDD_HHMM>.wav   one tone per note, as long as the note says (8 kHz, 8-bit, mono)
    device-retranscribe/REC_FILE/<folder>/...    `retranscribe.json` notes, seeded later by a spec
    fixtures/fixtures.json                       the `FAKE_FIXTURES` file: audio sha256 -> transcript, classification

The output is deterministic: the same notes give the same bytes and the same hashes. Every note has its own tone
period and length, so no two files share a hash. The text is invented; nothing here comes from real recordings.
"""

import hashlib
import json
import math
import sys
import wave
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NOTES_FILE = HERE / "notes.json"
RETRANSCRIBE_FILE = HERE / "retranscribe.json"
SAMPLE_RATE = 8000


def load_notes(path: Path = NOTES_FILE) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["notes"]
    return notes


def tone_bytes(duration_s: float, period: int) -> bytes:
    """Unsigned 8-bit samples of a sine whose period is `period` samples, for `duration_s` seconds."""
    one_period = bytes(round(128 + 90 * math.sin(2 * math.pi * i / period)) for i in range(period))
    total = round(duration_s * SAMPLE_RATE)
    return (one_period * (total // period + 1))[:total]


def write_wav(path: Path, duration_s: float, period: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(1)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(tone_bytes(duration_s, period))


def segments_for(text: list[str], duration_s: float) -> list[dict[str, Any]]:
    """One segment per sentence, spread over the duration in proportion to the sentence length."""
    weights = [max(len(sentence), 1) for sentence in text]
    total = sum(weights)
    out: list[dict[str, Any]] = []
    elapsed = 0
    for sentence, weight in zip(text, weights, strict=True):
        start = duration_s * elapsed / total
        elapsed += weight
        end = duration_s * elapsed / total
        out.append({"start": round(start, 2), "end": round(end, 2), "text": sentence})
    return out


def build(
    out_dir: Path, notes: list[dict[str, Any]] | None = None, extra_notes: list[dict[str, Any]] | None = None
) -> Path:
    """Write the recorder trees and the fixtures file under `out_dir`; return the fixtures file.

    `notes` go to `device/` (seeded at the start); `extra_notes` (default: `retranscribe.json`, only when `notes` is
    also the default) go to `device-retranscribe/`, which a spec seeds later. All of them are in the fixtures file."""
    if extra_notes is None:
        extra_notes = load_notes(RETRANSCRIBE_FILE) if notes is None else []
    notes = load_notes() if notes is None else notes
    recordings: dict[str, Any] = {}
    for tree, group in (("device", notes), ("device-retranscribe", extra_notes)):
        for note in group:
            audio = out_dir / tree / "REC_FILE" / note["file"]
            write_wav(audio, note["duration_s"], note["tone_period"])
            digest = hashlib.sha256(audio.read_bytes()).hexdigest()
            if digest in recordings:
                raise ValueError(f"{note['file']} has the same audio as another note; change its tone_period or length")
            entry: dict[str, Any] = {
                "duration_s": note["duration_s"],
                "language": "en",
                "segments": segments_for(note["text"], note["duration_s"]),
            }
            if note.get("classification"):
                entry["classification"] = note["classification"]
            recordings[digest] = entry
    fixtures = out_dir / "fixtures" / "fixtures.json"
    fixtures.parent.mkdir(parents=True, exist_ok=True)
    fixtures.write_text(json.dumps({"recordings": recordings}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return fixtures


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    out_dir = Path(argv[1])
    fixtures = build(out_dir)
    print(f"walkthrough fixtures: {fixtures} ({len(load_notes())} notes, recorder tree {out_dir / 'device'})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
