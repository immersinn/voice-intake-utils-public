# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/publish/: what goes into the public snapshot, what blocks it, and how it is pushed."""

import csv
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from public_snapshot import IN_PUBLIC_SNAPSHOT

from voiceintake.transfer.manifest import MANIFEST_COLUMNS

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "deploy/publish/build_snapshot.py"
PUSH = ROOT / "deploy/publish/push-snapshot.sh"
MANIFEST = "deploy/publish/manifest.txt"
SHA = "a1b2c3d" + "0" * 33
# Built from parts, so this file passes the check it tests.
HOME, MAC, WINDOWS = "/ho" + "me/jane/x", "/Us" + "ers/jane/x", "C:\\Us" + "ers\\jane\\x"
OWNER, STRANGER = "owner" + "@site.io", "jane" + "@corp.io"


def git(repo: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    cmd = ["git", "-C", str(repo), *who, *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout  # noqa: S603 -- fixed argv


class Repo:
    def __init__(self, path: Path):
        self.path = path
        path.mkdir()
        git(path, "init", "-q", "-b", "main")
        self.write("NOTICE", f"Copyright <{OWNER}>\n")

    def write(self, rel: str, content: str | bytes) -> None:
        dest = self.path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content.encode() if isinstance(content, str) else content)

    def commit(self, *patterns: str) -> None:
        self.write(MANIFEST, "\n".join(patterns) + "\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "x")

    def build(self, out: Path) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-I", str(BUILD), str(out), "--repo", str(self.path)]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 -- fixed argv


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / "out"


def files(out: Path) -> list[str]:
    return (out / "file-list.txt").read_text().splitlines()


def refused(repo: Repo, out: Path) -> list[str]:
    done = repo.build(out)
    assert done.returncode == 1, done.stdout + done.stderr
    assert not out.exists()
    return [line for line in done.stdout.splitlines() if not line.startswith("note: ")]


def test_selection(repo: Repo, out: Path):
    repo.write("tests/test_cli.py", "x")
    repo.write("tests/fixtures/audio/a.mp3", b"\0\xff")
    repo.write("docs/private.md", "x")
    repo.write("docs/sub/with space.md", "x")
    repo.write("notes/idea.md", "x")
    repo.commit("tests/**", "!tests/fixtures/audio/**", "!docs/private.md", "docs/**")
    assert repo.build(out).returncode == 0
    assert files(out) == ["docs/sub/with space.md", "tests/test_cli.py"]
    on_disk = sorted(str(p.relative_to(out / "tree")) for p in (out / "tree").rglob("*") if p.is_file())
    assert on_disk == [".public-snapshot", *files(out)]
    assert "notes/idea.md" in (out / "not-published.txt").read_text().splitlines()


def test_a_star_stays_in_its_folder(repo: Repo, out: Path):
    repo.write("a/x.md", "x")
    repo.write("a/b/x.md", "x")
    repo.commit("a/*.md")
    assert repo.build(out).returncode == 0
    assert files(out) == ["a/x.md"]


def test_the_working_tree_is_not_read(repo: Repo, out: Path):
    repo.write("docs/a.md", "committed")
    repo.commit("docs/**")
    repo.write("docs/a.md", "edited")
    repo.write("docs/draft.md", "draft")
    assert repo.build(out).returncode == 0
    assert files(out) == ["docs/a.md"]
    assert (out / "tree/docs/a.md").read_text() == "committed"


@pytest.mark.parametrize("stale", ["old/**", "!docs/renamed.md"])
def test_a_pattern_without_a_match_fails(repo: Repo, out: Path, stale: str):
    repo.write("docs/a.md", "x")
    repo.commit("docs/**", stale)
    assert refused(repo, out) == [f"{MANIFEST}: pattern matches no file: {stale}"]


def test_an_include_marked_optional_may_match_nothing_but_an_exclude_may_not(repo: Repo, out: Path):
    repo.write("docs/a.md", "x")
    repo.write("plans/p.md", "x")
    repo.commit("docs/**", "?plans/*.md", "?gone/*/design.md")
    assert repo.build(out).returncode == 0
    assert files(out) == ["docs/a.md", "plans/p.md"]
    repo.commit("docs/**", "?!docs/a.md")
    assert refused(repo, out.with_name("again")) == [f"{MANIFEST}: an exclude cannot be optional: ?!docs/a.md"]


@pytest.mark.parametrize("name", ["a.MD", "a.Md", "a.markdown"])
def test_markdown_is_recognised_whatever_its_suffix(repo: Repo, out: Path, name: str):
    repo.write("plans/p.md", "x")
    repo.write(f"docs/{name}", "# UAT: milestone 1\n\n[p](../plans/p.md)\n")
    repo.commit("docs/**")
    assert refused(repo, out) == [
        f"docs/{name}: UAT file under a name the manifest does not exclude",
        f"docs/{name}: links to unpublished plans/p.md",
    ]


def test_a_symlink_is_refused_and_not_followed(repo: Repo, out: Path):
    repo.write("docs/a.md", "x")
    (repo.path / "docs/env").symlink_to("../.env")
    repo.commit("docs/**")
    assert refused(repo, out) == ["docs/env: symlink"]


@pytest.mark.parametrize(
    "title",
    [
        "# UAT: milestone 3 (spans)",
        "# UAT M1 (stack): results",
        "\n##  uat - x",
        "\ufeff# UAT: x",
        "---\n# a comment\nid: x\n---\n<!-- note -->\n# UAT: x",
        "Some words first.\n\n# UAT M1 and M2",
        "UAT: milestone 1\n===",
        "Some words first.\n\nUAT: milestone 1\nsecond line\n---\n\n# Results",
    ],
)
def test_a_renamed_uat_file_is_refused(repo: Repo, out: Path, title: str):
    repo.write("openspec/changes/x/questions/uat-m1.md", "# UAT: milestone 1")  # keeps the exclude alive
    repo.write("openspec/changes/x/questions/m3-uat.md", f"{title}\n")
    repo.write("openspec/changes/x/questions/round-7.md", "# Remediation\n\n## UAT follow-ups\n")
    repo.commit("openspec/**", "!openspec/changes/**/uat-*.md")
    name = "openspec/changes/x/questions/m3-uat.md"
    assert refused(repo, out) == [f"{name}: UAT file under a name the manifest does not exclude"]


def test_a_snapshot_is_not_published_again(repo: Repo, out: Path):
    repo.write(".public-snapshot", "x")
    repo.commit("NOTICE")
    assert refused(repo, out) == [".public-snapshot: in the commit; this is a snapshot already"]


@pytest.mark.parametrize("char", ["\n", "\r", "\t", "\u2028"])
def test_a_line_break_in_a_name_is_refused(repo: Repo, out: Path, char: str):
    """It would hide the file from the scan that goes by file-list.txt, beside files named like its two halves."""
    for name in ("ui/a", "ui/package-lock.json", f"ui/a{char}ui/package-lock.json"):
        repo.write(name, "x")
    repo.commit("ui/**")
    name = f"ui/a{char}ui/package-lock.json"
    assert refused(repo, out) == [f"{name!r}: line break or control character in the name"]


def test_env_files_other_than_the_example_are_refused(repo: Repo, out: Path):
    repo.write("ui/.env.example", "KEY=\n")
    repo.write("ui/.env.local", "KEY=x\n")
    repo.commit("ui/**")
    assert refused(repo, out) == ["ui/.env.local: env file"]


def test_several_problems_are_listed_without_the_matched_text(repo: Repo, out: Path):
    repo.write("docs/clip.txt", b"ID3\0\0\xff\xfb")  # a renamed recording
    repo.write("docs/big.txt", "a" * (1024 * 1024 + 1))
    repo.write("docs/mail.md", f"write to {STRANGER}")
    repo.commit("docs/**")
    problems = refused(repo, out)
    assert problems == [
        "docs/big.txt: larger than 1 MiB",
        "docs/clip.txt: binary content",
        "docs/mail.md: unknown email address",
    ]


OTHER_NAMES = [p.replace("jane", name) for p in (HOME, MAC, WINDOWS) for name in ("_jane", "Élodie")]


@pytest.mark.parametrize("text", [HOME, MAC, WINDOWS, WINDOWS.replace("\\", "\\\\"), HOME.upper(), *OTHER_NAMES])
def test_home_paths_are_refused(repo: Repo, out: Path, text: str):
    repo.write("docs/a.md", f"see {text} there")
    repo.commit("docs/**")
    assert refused(repo, out) == ["docs/a.md: home path of a real user"]


def test_placeholders_and_known_addresses_pass(repo: Repo, out: Path):
    places = "/home/vscode/.cache /home/user/a.md"
    addresses = "a@example.com 1+x[bot]@users.noreply.github.com noreply@site.io ${4:-git@github.com:o/r.git}"
    repo.write("docs/a.md", f"{places} {OWNER} {addresses}")
    repo.commit("docs/**")
    done = repo.build(out)
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize(
    "link",
    [
        "[p](../plans/p.md)",
        "[p](<../plans/p.md#top>)",
        "[p](../plans)",
        "[p]: ../plans/p.md",
        "[p](../plans/p.md?raw=true#x)",
    ],
)
def test_a_link_to_an_unpublished_file_is_refused(repo: Repo, out: Path, link: str):
    repo.write("plans/p.md", "x")
    repo.write("docs/a.md", f"{link}\n")
    repo.commit("docs/**")
    assert refused(repo, out) == [f"docs/a.md: links to unpublished plans{'/p.md' if 'p.md' in link else ''}"]


@pytest.mark.parametrize("link", ["[p](<../plans/private plan.md>)", "[p]: <../plans/private plan.md>"])
def test_a_bracketed_link_with_spaces_is_refused(repo: Repo, out: Path, link: str):
    repo.write("plans/private plan.md", "x")
    repo.write("docs/a.md", f"{link}\n")
    repo.commit("docs/**")
    assert refused(repo, out) == ["docs/a.md: links to unpublished plans/private plan.md"]


@pytest.mark.parametrize(
    "target",
    [
        "p(a(b(c)))_d.md",
        r"p\(a\(b\(c\)\)\)\_d.md",
        r"p(a(b\(c\)))\_d.md",
        "p%28a(b(c))%29_d.md",
        "p&#40;a(b(c))&#41;_d.md",
        r"<p(a(b(c)))\_d.md>",
    ],
)
@pytest.mark.parametrize("link", ["[p](../plans/{}) and [q](a.md)", "[p]: ../plans/{}"])
def test_a_link_with_parentheses_or_escapes_is_refused(repo: Repo, out: Path, link: str, target: str):
    repo.write("plans/p(a(b(c)))_d.md", "x")
    written = link.format(target).replace("../plans/<", "<../plans/")
    repo.write("docs/a.md", f"{written}\n")
    repo.commit("docs/**")
    assert refused(repo, out) == ["docs/a.md: links to unpublished plans/p(a(b(c)))_d.md"]


def test_an_archived_record_may_link_to_an_unpublished_file(repo: Repo, out: Path):
    repo.write(
        "openspec/changes/archive/x/gate.md", "[u](questions/uat-m1.md) [web](https://x.example.com) [gone](nope.md)"
    )
    repo.write("openspec/changes/archive/x/questions/uat-m1.md", "x")
    repo.commit("openspec/**", "!openspec/changes/**/uat-*.md")
    done = repo.build(out)
    assert done.returncode == 0
    record = "openspec/changes/archive/x"
    assert f"note: {record}/gate.md: links to unpublished {record}/questions/uat-m1.md\n" in done.stdout


def test_an_existing_output_or_unknown_commit_is_an_error(repo: Repo, out: Path):
    repo.commit("NOTICE")
    cmd = [sys.executable, "-I", str(BUILD), str(out), "--repo", str(repo.path), "--commit", "nope"]
    assert subprocess.run(cmd, capture_output=True, check=False).returncode == 2  # noqa: S603 -- fixed argv
    out.mkdir()
    assert repo.build(out).returncode == 2


def test_this_repository(out: Path):
    """The real manifest on HEAD. In the public copy the private files, and so their patterns, are absent."""
    if IN_PUBLIC_SNAPSHOT:
        pytest.skip("runs in the private repository only")
    done = Repo.build(_at(ROOT), out)
    assert done.returncode == 0, done.stdout + done.stderr
    published = files(out)
    assert not [p for p in published if p.endswith((".mp3", ".wav")) or "/uat-" in p or p.startswith("plans/")]
    # Of the planning, only these kinds of file (design row 19): the rest quotes the owner or real transcripts.
    kinds = re.compile(
        r"openspec/(CLAUDE\.md|WORKFLOW\.md|config\.yaml|specs/.+"
        r"|changes/(archive/)?[^/]+/(README|proposal|design|tasks)\.md|changes/(archive/)?[^/]+/\.openspec\.yaml"
        r"|changes/(archive/)?[^/]+/(specs|results)/.+)"
    )
    planning = [p for p in published if p.startswith(("openspec/", "questions/"))]
    assert planning and [p for p in planning if not kinds.fullmatch(p)] == []
    assert "raw-data/manifest.csv" not in published and "raw-data/manifest.example.csv" in published
    assert "tests/fixtures/README.md" not in published
    workflows = git(ROOT, "ls-tree", "-r", "--name-only", "HEAD", ".github/workflows/").splitlines()
    assert workflows and set(workflows) <= set(published)


def _at(path: Path) -> Repo:
    repo = Repo.__new__(Repo)
    repo.path = path
    return repo


def test_the_example_manifest_has_the_real_columns_and_invented_rows():
    rows = list(csv.reader((ROOT / "raw-data/manifest.example.csv").read_text().splitlines()))
    assert tuple(rows[0]) == MANIFEST_COLUMNS
    assert len(rows) > 1
    assert all(
        len(r) == len(MANIFEST_COLUMNS) and r[0].startswith("00000000-") and set(r[1]) <= set("012") for r in rows[1:]
    )


@pytest.mark.parametrize("script", ["fresh-run.sh", "compare-smoke.sh"])
def test_scripts_stop_before_starting_without_a_recording(tmp_path: Path, script: str):
    (tmp_path / "deploy").mkdir()
    copy = tmp_path / "deploy" / script
    copy.write_text((ROOT / "deploy" / script).read_text())
    done = subprocess.run(["bash", str(copy)], capture_output=True, text=True, check=False)  # noqa: S603, S607 -- fixed argv
    assert done.returncode == 2
    assert "no recording tests/fixtures/audio/" in done.stderr


class Public:
    """A local bare repository in place of the public one, and a fake `gh` that answers the run count."""

    def __init__(self, tmp: Path):
        self.remote, self.tree, self.bin = tmp / "public.git", tmp / "tree", tmp / "bin"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)  # noqa: S603, S607
        self.tree.mkdir()
        self.bin.mkdir()
        (self.tree / "LICENSE").write_text("AGPL")
        self.gh("echo 0")

    def gh(self, body: str) -> None:
        (self.bin / "gh").write_text(f"#!/bin/sh\n{body}\n")
        (self.bin / "gh").chmod(0o755)

    def push(self, sha: str = SHA) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}
        cmd = ["bash", str(PUSH), str(self.tree), sha, "o/public", str(self.remote)]
        return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)  # noqa: S603 -- fixed argv

    def commits(self) -> int:
        return int(git(self.remote, "rev-list", "--count", "--all").strip())


@pytest.fixture
def public(tmp_path: Path) -> Public:
    return Public(tmp_path)


def test_first_publish_then_update_then_no_change(public: Public):
    (public.tree / ".gitignore").write_text("*.csv\n")
    (public.tree / "manifest.example.csv").write_text("x")  # ignored by the snapshot's own rules, still published
    (public.tree / "old.md").write_text("x")
    assert public.push().returncode == 0
    listed = git(public.remote, "ls-tree", "-r", "--name-only", "main").split()
    assert listed == [".gitignore", "LICENSE", "manifest.example.csv", "old.md"]
    head = git(public.remote, "log", "-1", "--format=%an|%ae|%s", "main").strip()
    assert head == "github-actions[bot]|41898282+github-actions[bot]@users.noreply.github.com|Publish a1b2c3d"

    (public.tree / "old.md").unlink()
    (public.tree / "LICENSE").write_text("AGPL 3")
    assert public.push().returncode == 0
    assert "old.md" not in git(public.remote, "ls-tree", "-r", "--name-only", "main")
    assert public.commits() == 2

    done = public.push()
    assert done.returncode == 0 and "no change" in done.stdout
    assert public.commits() == 2


@pytest.mark.parametrize(
    ("gh", "message"),
    [("echo 1", "turn GitHub Actions off"), ("exit 1", "cannot read the workflow runs"), ("echo null", "no run count")],
)
def test_push_is_refused_unless_the_public_run_count_is_zero(public: Public, gh: str, message: str):
    public.gh(gh)
    done = public.push()
    assert done.returncode == 1 and message in done.stderr
    assert public.commits() == 0


def test_push_refuses_a_folder_that_is_no_snapshot_and_a_short_sha(public: Public):
    assert "full commit id" in public.push("a1b2c3d").stderr
    (public.tree / "LICENSE").unlink()
    assert "not a snapshot" in public.push().stderr
    assert public.commits() == 0


@pytest.mark.parametrize(("build", "scan", "plain", "code"), [(0, 0, 0, 0), (1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1)])
def test_check_snapshot_passes_only_when_build_and_scans_do(
    tmp_path: Path, build: int, scan: int, plain: int, code: int
):
    """The script with a stand-in builder and gitleaks: any failure is the script's failure.

    The second scan sees the listed files as 1.txt, 2.txt, ...; its findings are reported under their real names."""
    folder, out, programs = tmp_path / "publish", tmp_path / "out", tmp_path / "bin"
    folder.mkdir()
    programs.mkdir()
    script = folder / "check-snapshot.sh"
    script.write_text((ROOT / "deploy/publish/check-snapshot.sh").read_text())
    (folder / "build_snapshot.py").write_text(
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "(out / 'tree/ui').mkdir(parents=True)\n"
        "(out / 'tree/a b.md').write_text('one')\n"
        "(out / 'tree/ui/package-lock.json').write_text('two')\n"
        "(out / 'file-list.txt').write_text('a b.md\\nui/package-lock.json\\n')\n"
        f"sys.exit({build})\n"
    )
    gitleaks = programs / "gitleaks"
    gitleaks.write_text(
        "#!/bin/sh\n"
        "for dir; do :; done\n"
        f'if [ "$dir" = "{out}/tree" ]; then echo "$@" > "{tmp_path}/args"; exit {scan}; fi\n'
        f'echo "$@" > "{tmp_path}/plain-args"; cp -R "$dir" "{tmp_path}/plain"\n'
        """echo '[{"File": "/x/2.txt", "RuleID": "some-rule", "Match": "REDACTED"}]'\n"""
        f"exit {plain}\n"
    )
    gitleaks.chmod(0o755)
    done = subprocess.run(  # noqa: S603 -- fixed argv
        ["bash", str(script), str(out), "HEAD"],  # noqa: S607
        env={**os.environ, "PATH": f"{programs}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == code, done.stderr
    assert (tmp_path / "args").exists() is (build == 0)
    assert (tmp_path / "plain-args").exists() is (build == 0 and scan == 0)
    for name in ("args", "plain-args"):
        if (tmp_path / name).exists():
            args = (tmp_path / name).read_text().split()
            assert {"--ignore-gitleaks-allow", "--redact", "--exit-code", f"{folder}/gitleaks.toml"} <= set(args)
            assert args[args.index("--gitleaks-ignore-path") + 1] == f"{out}/no-ignore-file"
    if (tmp_path / "plain").exists():
        copies = {p.name: p.read_text() for p in (tmp_path / "plain").iterdir()}
        assert copies == {"1.txt": "one", "2.txt": "two"}
    assert ("ui/package-lock.json: some-rule" in done.stderr) is (plain == 1)
