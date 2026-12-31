# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/fetch-model.py: the pinned model fetch (adopt-fluid-speech-pro task 1.2, design rows 19 and 36)."""

import hashlib
import importlib.util
import io
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "deploy" / "fetch-model.py"
REVISION = "a" * 40
OLD_REVISION = "b" * 40
POISON = b"POISON-TRANSCRIPT-TEXT"


@pytest.fixture(scope="module")
def fm():
    spec = importlib.util.spec_from_file_location("fetch_model", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONTENT = {"one.bin": b"first file", "two.bin.data": b"x" * 3000, "vad.onnx": b"vad bytes"}


def make_pins(content=CONTENT, revision=REVISION):
    names = list(content)

    def entry(name):
        return {"name": name, "size": len(content[name]), "sha256": hashlib.sha256(content[name]).hexdigest()}

    return {
        "repo": "owner/model",
        "revision": revision,
        "files": [entry(n) for n in names[:-1]],
        "vad": {**entry(names[-1]), "url": "https://example.org/vad.onnx"},
    }


class Opener:
    """Serves CONTENT by URL, records requests, and can alter or break a stream."""

    def __init__(self, content=CONTENT, override=None, fail_after=None):
        self.by_url = {}
        self.requests = []
        self.override = override or {}
        self.fail_after = fail_after
        for name, data in content.items():
            url = (
                "https://example.org/vad.onnx"
                if name == "vad.onnx"
                else f"https://huggingface.co/owner/model/resolve/{REVISION}/{name}"
            )
            self.by_url[url] = (name, data)

    def __call__(self, url):
        self.requests.append(url)
        name, data = self.by_url[url]
        data = self.override.get(name, data)
        stream = io.BytesIO(data)
        if self.fail_after is not None and name == "two.bin.data":
            limit = self.fail_after
            real_read = stream.read
            calls = {"n": 0}

            def read(n=-1):
                calls["n"] += 1
                if calls["n"] > limit:
                    raise ConnectionResetError("boom " + POISON.decode())
                return real_read(min(n, 1000))

            stream.read = read  # type: ignore[method-assign]
        return stream


def write_pins(tmp_path, pins):
    path = tmp_path / "pins.json"
    path.write_text(json.dumps(pins))
    return path


def run(fm, tmp_path, pins, opener, dest=None):
    dest = dest or tmp_path / "models" / "m"
    return fm.main(["--pins", str(write_pins(tmp_path, pins)), "--dest", str(dest)], opener=opener), dest


def leftovers(dest):
    return [p.name for p in dest.parent.iterdir() if p != dest]


def test_fetches_all_files_and_writes_marker_last(fm, tmp_path):
    opener = Opener()
    order = []
    real = fm.fetch_file

    def spy(op, url, entry, target):
        real(op, url, entry, target)
        order.append(entry["name"])

    fm.fetch_file, saved = spy, fm.fetch_file
    try:
        code, dest = run(fm, tmp_path, make_pins(), opener)
    finally:
        fm.fetch_file = saved
    assert code == 0
    assert order == list(CONTENT)
    for name, data in CONTENT.items():
        assert (dest / name).read_bytes() == data
    assert (dest / ".complete").read_text() == REVISION + "\n"
    assert leftovers(dest) == []
    assert opener.requests[0] == f"https://huggingface.co/owner/model/resolve/{REVISION}/one.bin"
    assert opener.requests[-1] == "https://example.org/vad.onnx"


def test_changed_byte_fails_naming_file_and_leaves_nothing(fm, tmp_path, capsys):
    changed = bytearray(CONTENT["two.bin.data"])
    changed[5] ^= 1
    code, dest = run(fm, tmp_path, make_pins(), Opener(override={"two.bin.data": bytes(changed)}))
    err = capsys.readouterr().err
    assert code == 1
    assert "two.bin.data" in err and "sha256" in err and "expected" in err
    assert not dest.exists()
    assert leftovers(dest) == []


def test_short_file_fails_before_hashing(fm, tmp_path, capsys, monkeypatch):
    hashed = []
    monkeypatch.setattr(fm, "sha256_file", lambda p: hashed.append(p) or "")
    code, dest = run(fm, tmp_path, make_pins(), Opener(override={"one.bin": b"short"}))
    err = capsys.readouterr().err
    assert code == 1
    assert "one.bin" in err and "size" in err
    assert hashed == []
    assert not dest.exists() and leftovers(dest) == []


def test_longer_stream_is_refused_and_not_read_past_pin(fm, tmp_path, capsys, monkeypatch):
    hashed = []
    monkeypatch.setattr(fm, "sha256_file", lambda p: hashed.append(p) or "")
    big = CONTENT["one.bin"] + b"more"
    code, dest = run(fm, tmp_path, make_pins(), Opener(override={"one.bin": big}))
    assert code == 1
    assert "one.bin" in capsys.readouterr().err
    assert hashed == []
    assert not dest.exists() and leftovers(dest) == []


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x", "a/b", "a\\b", "..", ".", "", ".hidden", "C:\\x"])
def test_unsafe_name_refused_with_no_request(fm, tmp_path, capsys, bad):
    pins = make_pins()
    pins["files"][0]["name"] = bad
    opener = Opener()
    code, dest = run(fm, tmp_path, pins, opener)
    assert code == 2
    assert opener.requests == []
    assert not dest.exists()
    assert "unsafe file name" in capsys.readouterr().err


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(revision="main"),
        lambda p: p["files"][0].update(sha256="zz"),
        lambda p: p["files"][0].update(size=0),
        lambda p: p["files"][0].update(size="3"),
        lambda p: p["vad"].update(url="http://example.org/vad.onnx"),
        lambda p: p["files"][1].update(name="one.bin"),
        lambda p: p.update(files=[]),
    ],
)
def test_bad_pins_exit_2_without_request(fm, tmp_path, mutate):
    pins = make_pins()
    mutate(pins)
    opener = Opener()
    code, dest = run(fm, tmp_path, pins, opener)
    assert code == 2 and opener.requests == [] and not dest.exists()


def test_unreadable_pins_exit_2(fm, tmp_path):
    assert fm.main(["--pins", str(tmp_path / "missing.json"), "--dest", str(tmp_path / "d")]) == 2


def test_interrupted_fetch_leaves_no_marker_and_no_temp_folder(fm, tmp_path, capsys):
    code, dest = run(fm, tmp_path, make_pins(), Opener(fail_after=1))
    err = capsys.readouterr().err
    assert code == 1
    assert "two.bin.data" in err and "ConnectionResetError" in err
    assert POISON.decode() not in err
    assert not dest.exists() and leftovers(dest) == []


def test_error_text_holds_no_file_contents(fm, tmp_path, capsys):
    code, _ = run(fm, tmp_path, make_pins(), Opener(override={"one.bin": POISON}))
    err = capsys.readouterr().err
    assert code == 1 and POISON.decode() not in err


def test_http_error_reports_type_and_code(fm, tmp_path, capsys):
    import urllib.error

    def opener(url):
        raise urllib.error.HTTPError(url, 404, POISON.decode(), None, None)  # type: ignore[arg-type]

    code, _ = run(fm, tmp_path, make_pins(), opener)
    err = capsys.readouterr().err
    assert code == 1 and "HTTPError 404" in err and POISON.decode() not in err


def test_warm_dest_makes_no_request(fm, tmp_path, capsys):
    code, dest = run(fm, tmp_path, make_pins(), Opener())
    assert code == 0
    opener = Opener()
    code, _ = run(fm, tmp_path, make_pins(), opener, dest)
    assert code == 0 and opener.requests == []
    assert "already present" in capsys.readouterr().out


def test_other_revision_is_refetched_and_replaced(fm, tmp_path):
    dest = tmp_path / "models" / "m"
    dest.mkdir(parents=True)
    for name, data in CONTENT.items():
        (dest / name).write_bytes(data)
    (dest / ".complete").write_text(OLD_REVISION + "\n")
    (dest / "stale.txt").write_text("old")
    opener = Opener()
    code, _ = run(fm, tmp_path, make_pins(), opener, dest)
    assert code == 0 and len(opener.requests) == 3
    assert (dest / ".complete").read_text() == REVISION + "\n"
    assert not (dest / "stale.txt").exists()


def test_warm_marker_but_wrong_size_is_refetched(fm, tmp_path):
    code, dest = run(fm, tmp_path, make_pins(), Opener())
    (dest / "one.bin").write_bytes(b"cut")
    opener = Opener()
    code, _ = run(fm, tmp_path, make_pins(), opener, dest)
    assert code == 0 and opener.requests and (dest / "one.bin").read_bytes() == CONTENT["one.bin"]


def test_failed_refetch_keeps_nothing_new_but_no_temp(fm, tmp_path):
    code, dest = run(fm, tmp_path, make_pins(), Opener())
    (dest / ".complete").write_text(OLD_REVISION + "\n")
    code, _ = run(fm, tmp_path, make_pins(), Opener(override={"vad.onnx": b"bad"}), dest)
    assert code == 1
    assert leftovers(dest) == []


def test_committed_pins_validate(fm):
    pins = json.loads((REPO / "deploy" / "model-pins.json").read_text())
    plan = fm.validate_pins(pins)
    names = [entry["name"] for _, entry in plan]
    assert len(pins["files"]) == 7 and len(names) == 8 and len(set(names)) == 8
    assert plan[-1][0].startswith("https://")
