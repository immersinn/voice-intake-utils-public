# SPDX-License-Identifier: AGPL-3.0-or-later
"""The spec-review Markdown checker: links to local absolute paths (round 9 F5)."""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_md", REPO / ".claude" / "skills" / "spec-review" / "check_md.py")
assert spec and spec.loader
check_md = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_md)


def run(tmp_path: Path, text: str) -> list[str]:
    path = tmp_path / "doc.md"
    path.write_text(text)
    return check_md.check_file(path)


@pytest.mark.parametrize(
    "line",
    [
        "See [x](/home/user/a.md) now.",
        "See [x](/tmp/a.md).",
        "See [x](~/notes/a.md).",
        "See [x](file:///etc/a.md).",
        "See [x](</home/user/my file.md>).",
        "[id]: /home/user/a.md",
        "[id]: <file:///a.md>",
        '[id]: /home/user/a.md "Details"',  # a title (Copilot on PR 53)
        "[id]: /home/user/a.md 'Details'",
        "[id]: <file:///a.md> (Details)",
        "Open <file:///home/user/a.md> please",
        "Site root [x](/api/x) is flagged too.",
    ],
)
def test_local_path_links_flagged(tmp_path: Path, line: str) -> None:
    findings = run(tmp_path, line + "\n")
    assert len(findings) == 1
    assert "doc.md:1:" in findings[0]
    assert "relative link" in findings[0]


def test_message_names_target(tmp_path: Path) -> None:
    assert "'/home/u/a.md'" in run(tmp_path, "[x](/home/u/a.md)\n")[0]


@pytest.mark.parametrize(
    "line",
    [
        "[x](https://example.com/a)",
        "[x](http://example.com/a)",
        "[x](mailto:a@b.c)",
        "[x](#anchor)",
        "[x](../docs/a.md)",
        "[x](a/b.md#frag)",
        "[id]: ../a.md",
        '[id]: ../a.md "Details"',
        "[id]: <>",  # an empty destination (Copilot on PR 53)
        '[id]: <> "Details"',
        "<https://example.com>",
        "Write `[x](/home/u/a.md)` as a relative link.",
        "A `[id]: /tmp/a` definition in code.",
    ],
)
def test_other_links_not_flagged(tmp_path: Path, line: str) -> None:
    assert run(tmp_path, line + "\n") == []


def test_fenced_code_not_flagged(tmp_path: Path) -> None:
    assert run(tmp_path, "```text\n[x](/home/u/a.md)\n[id]: /tmp/a\n```\n") == []


def test_line_number_and_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.md"
    bad.write_text("ok\n\n[x](/home/u/a.md)\n")
    good = tmp_path / "good.md"
    good.write_text("[x](a.md)\n")
    assert check_md.main([str(good)]) == 0
    assert "No issues found." in capsys.readouterr().out
    assert check_md.main([str(tmp_path)]) == 1
    assert "bad.md:3:" in capsys.readouterr().out
