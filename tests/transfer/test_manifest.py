# SPDX-License-Identifier: AGPL-3.0-or-later
import csv
import io

from voiceintake.transfer.manifest import MANIFEST_COLUMNS, render_csv


def test_render_csv_writes_names_exactly_as_stored() -> None:
    """No formula escaping (F14, accepted in round 13 Q5): the manifest is data, never opened as a spreadsheet."""
    row = ("01a1e1b3-4b55-7734-9ca2-35e626daf0ad", "ab" * 32, "=cmd", "REC_FILE/-note.mp3", "", "", "transfer")
    parsed = list(csv.reader(io.StringIO(render_csv([row]))))
    assert parsed[0] == list(MANIFEST_COLUMNS)
    assert parsed[1] == list(row)


def test_write_manifest_holds_a_shared_lock_from_read_to_replace(tmp_path, monkeypatch) -> None:
    """A second writer (another process or container) blocks on the lock while the first reads and replaces, so an older
    snapshot can never be published after a newer one."""
    import fcntl

    from voiceintake.transfer import manifest

    seen: list[bool] = []

    def rows_while_locked(_session):
        with (tmp_path / manifest.LOCK_NAME).open("a") as other:
            try:
                fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                seen.append(True)  # held by write_manifest, as it must be during the read
            else:
                seen.append(False)
        return [("id", "ab" * 32, "a.mp3", "", "", "", "transfer")]

    monkeypatch.setattr(manifest, "rows", rows_while_locked)
    final = manifest.write_manifest(None, tmp_path)  # type: ignore[arg-type]
    assert seen == [True]
    assert final.read_text().splitlines()[1].startswith("id,")
    with (tmp_path / manifest.LOCK_NAME).open("a") as again:  # released afterwards
        fcntl.flock(again.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert not list(tmp_path.glob("*.tmp"))
