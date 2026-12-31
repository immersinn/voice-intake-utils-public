# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/spdx-check.py: the SPDX header check run by `make spdx-check` (task 10.9)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("spdx_check", REPO / "deploy" / "spdx-check.py")
assert spec and spec.loader
spdx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(spdx)

PY, SH, TS, CSS = (
    f"# {spdx.TAG}",
    f"# {spdx.TAG}",
    f"// {spdx.TAG}",
    f"/* {spdx.TAG} */",
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)  # noqa: S603, S607 -- fixed argv, no shell
    return tmp_path


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_missing_header_reported_and_exit_1(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(repo, "a.py", "x = 1\n")
    write(repo, "ok.py", f"{PY}\nx = 1\n")
    assert spdx.main(["--root", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "a.py:" in out and "ok.py" not in out


def test_clean_repo_exit_0(repo: Path) -> None:
    write(repo, "a.py", f"{PY}\n")
    assert spdx.main(["--root", str(repo)]) == 0


def test_fix_places_header_by_file_kind(repo: Path) -> None:
    write(repo, "s.sh", "#!/usr/bin/env bash\nset -e\n")
    write(repo, "m.py", "")
    write(repo, "ui/a.tsx", "export {};\n")
    write(repo, "ui/a.css", '@charset "UTF-8";\n@import "x";\n')
    write(repo, "deploy/py.Dockerfile", "# syntax=docker/dockerfile:1\n# escape=`\nFROM scratch\n")
    write(repo, "Makefile", "all:\n")
    assert spdx.main(["--root", str(repo), "--fix"]) == 0
    assert (repo / "s.sh").read_text() == f"#!/usr/bin/env bash\n{SH}\nset -e\n"
    assert (repo / "m.py").read_text() == f"{PY}\n"
    assert (repo / "ui/a.tsx").read_text().startswith(f"{TS}\n")
    assert (repo / "ui/a.css").read_text() == f'@charset "UTF-8";\n{CSS}\n@import "x";\n'
    assert (repo / "deploy/py.Dockerfile").read_text() == (
        f"# syntax=docker/dockerfile:1\n# escape=`\n{PY}\nFROM scratch\n"
    )
    assert (repo / "Makefile").read_text() == f"{PY}\nall:\n"
    assert spdx.main(["--root", str(repo)]) == 0


def test_fix_is_idempotent_and_moves_misplaced_header(repo: Path) -> None:
    write(repo, "a.py", f'"""doc."""\n{PY}\nx = 1\n')
    spdx.main(["--root", str(repo), "--fix"])
    first = (repo / "a.py").read_text()
    assert first == f'{PY}\n"""doc."""\nx = 1\n'
    spdx.main(["--root", str(repo), "--fix"])
    assert (repo / "a.py").read_text() == first


def test_header_after_shebang_required(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(repo, "s.sh", f"#!/bin/sh\nset -e\n{SH}\n")
    assert spdx.main(["--root", str(repo)]) == 1
    assert "s.sh" in capsys.readouterr().out


def test_wrong_comment_form_reported(repo: Path) -> None:
    write(repo, "a.ts", f"# {spdx.TAG}\n")
    assert spdx.main(["--root", str(repo)]) == 1


def test_excluded_and_out_of_scope_ignored(repo: Path) -> None:
    write(repo, "tests/fixtures/f.py", "x = 1\n")
    write(repo, "ui/node_modules/p/i.js", "x\n")
    write(repo, "ui/src/api/schema.d.ts", "export {};\n")
    write(repo, "README.md", "text\n")
    write(repo, "c.yaml", "a: 1\n")
    write(repo, "ignored.py", "x = 1\n")
    write(repo, ".gitignore", "ignored.py\n")
    assert spdx.main(["--root", str(repo)]) == 0


def test_tracked_and_untracked_files_both_checked(repo: Path) -> None:
    write(repo, "t.py", "x = 1\n")
    subprocess.run(["git", "add", "t.py"], cwd=repo, check=True)  # noqa: S603, S607 -- fixed argv, no shell
    write(repo, "u.py", "x = 1\n")
    missing, total = spdx.run(repo, fix=False)
    assert missing == ["t.py", "u.py"] and total == 2


def test_every_exclusion_has_a_reason() -> None:
    assert all(reason for reason in spdx.EXCLUDED.values())


def test_real_repo_passes() -> None:
    missing, total = spdx.run(REPO, fix=False)
    assert missing == [] and total > 100
