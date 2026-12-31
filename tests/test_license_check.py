# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy/license-check.py: the dependency licence gate run by `make license-check` (task 10.7)."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "deploy" / "license-check.py"


@pytest.fixture(scope="module")
def lc():
    spec = importlib.util.spec_from_file_location("license_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def policy(lc):
    return lc.load_policy(REPO / "security" / "licenses.toml")


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("MIT", True),
        ("GPL-2.0-only", False),
        ("MIT OR GPL-2.0-only", True),
        ("MIT AND GPL-2.0-only", False),
        ("MPL-2.0 AND (Apache-2.0 OR MIT)", True),
        ("GPL-2.0-only AND (Apache-2.0 OR MIT)", False),
        ("GPL-3.0-or-later WITH Bison-exception-2.2", True),
        ("GPL-2.0-only OR GPL-3.0-only", True),
        ("(MIT", True),  # an unclosed parenthesis is tolerated, the operands still decide
        ("MIT MIT", False),  # trailing garbage is not silently accepted
        ("", False),
    ],
)
def test_expression(lc, expr, expected):
    allowed = {"MIT", "Apache-2.0", "MPL-2.0", "GPL-3.0-or-later", "GPL-3.0-only"}
    assert lc.eval_expression(expr, lambda lic: lic in allowed) is expected


def entry(lc, lic, tier="runtime", pkg="pkg", eco="python"):
    return lc.Entry(tier, eco, pkg, lic)


def test_policy_allows_compatible_and_rejects_the_rest(lc, policy):
    ok = ["MIT", "Apache-2.0", "LGPL-3.0-only", "MPL-2.0", "GPL-3.0-or-later", "AGPL-3.0-or-later", "BlueOak-1.0.0"]
    bad = ["GPL-2.0-only", "SSPL-1.0", "Proprietary", "CC-BY-NC-4.0", "none", "unknown"]
    assert lc.evaluate([entry(lc, lic) for lic in ok], policy) == []
    problems = lc.evaluate([entry(lc, lic) for lic in bad], policy)
    assert len(problems) == len(bad)
    assert "GPL-2.0-only" in problems[0]


def test_dev_tier_has_extra_allowed_runtime_does_not(lc, policy):
    assert lc.evaluate([entry(lc, "CC-BY-4.0", tier="dev")], policy) == []
    assert len(lc.evaluate([entry(lc, "CC-BY-4.0", tier="runtime")], policy)) == 1


def test_alias_and_exception(lc, policy):
    assert lc.evaluate([entry(lc, "Python Software Foundation License")], policy) == []
    odd = "as found in the LICENSE file"
    assert lc.evaluate([entry(lc, odd, pkg="sherpa_onnx")], policy) == []
    # the exception is for one package and one declared string only
    assert len(lc.evaluate([entry(lc, odd, pkg="other")], policy)) == 1
    assert len(lc.evaluate([entry(lc, "something else", pkg="sherpa_onnx")], policy)) == 1


def test_exception_accepted_ids_apply_to_that_package_only(lc, policy):
    expr = "Apache-2.0 AND CNRI-Python"
    assert lc.evaluate([entry(lc, expr, pkg="regex")], policy) == []
    assert len(lc.evaluate([entry(lc, expr, pkg="other")], policy)) == 1
    assert len(lc.evaluate([entry(lc, "CNRI-Python", pkg="other")], policy)) == 1


def test_entries_from_report(lc):
    report = {
        "Results": [
            {"Class": "lang-pkgs", "Target": "uv.lock"},
            {"Class": "license", "Target": "Python", "Licenses": [{"PkgName": "a", "Name": "MIT", "FilePath": "f"}]},
            {"Class": "license", "Target": "Node.js", "Licenses": [{"PkgName": "b", "Name": "ISC"}]},
            {"Class": "license", "Target": "OS Packages", "Licenses": [{"PkgName": "c", "Name": "GPL-2.0-only"}]},
        ]
    }
    got = lc.entries_from(report, "runtime")
    assert [(e.ecosystem, e.package, e.declared) for e in got] == [("python", "a", "MIT"), ("npm", "b", "ISC")]
    assert lc.entries_from({}, "dev") == []


def test_missing_python_flags_distribution_without_licence(lc, tmp_path):
    for name in ("seen-1.0", "unseen-2.0", "voiceintake-0.0.1"):
        (tmp_path / f"{name}.dist-info").mkdir()
    problems = lc.missing_python(tmp_path, [lc.Entry("runtime", "python", "Seen", "MIT")])
    assert problems == ["python package unseen: no licence found in unseen-2.0.dist-info/METADATA"]


def test_missing_npm_flags_installed_package_without_licence(lc, tmp_path):
    keys = ["node_modules/a", "node_modules/b", "node_modules/c", "node_modules/a/node_modules/b"]
    (tmp_path / "package-lock.json").write_text(json.dumps({"packages": {"": {}, **{k: {} for k in keys}}}))
    manifests = {"a": '{"license": "MIT"}', "b": '{"licenses": [{"type": "ISC"}]}'}
    for key in keys[:2]:  # c is an optional platform package that is not installed
        (tmp_path / key).mkdir(parents=True)
        (tmp_path / key / "package.json").write_text(manifests[key[-1]])
    (tmp_path / keys[3]).mkdir(parents=True)
    (tmp_path / keys[3] / "package.json").write_text("{}")
    problems = lc.missing_npm(tmp_path)
    assert problems == ["npm package b: no licence found in node_modules/a/node_modules/b/package.json"]


def test_main_fails_on_incompatible_dependency(lc, monkeypatch, capsys):
    bad = [lc.Entry("dev", "python", "fakegpl", "GPL-2.0-only")]
    monkeypatch.setattr(lc, "scan_source", lambda root: (bad, [], {"dev python": 1}))
    assert lc.main(["--root", str(REPO)]) == 1
    assert "fakegpl" in capsys.readouterr().err


def test_main_passes_and_image_mode(lc, monkeypatch, capsys):
    good = [lc.Entry("runtime", "python", "x", "MIT")]
    monkeypatch.setattr(lc, "scan_source", lambda root: (good, [], {"runtime python": 1}))
    assert lc.main(["--root", str(REPO)]) == 0
    monkeypatch.setattr(lc, "scan_image", lambda root, image: (good, {f"{image} python": 1}))
    assert lc.main(["--root", str(REPO), "--image", "vi-py:ci"]) == 0
    assert "license-check: ok" in capsys.readouterr().out


def test_trivy_version_is_read_from_the_makefile(lc):
    assert lc.trivy_version(REPO).count(".") == 2
