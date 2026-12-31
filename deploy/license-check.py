#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail when a dependency has a licence that is not compatible with AGPL-3.0 (task 10.7, docs/licensing.md).

Trivy's licence scanner (the version pinned in the Makefile) reads each package's declared licence; the policy in
security/licenses.toml says which are allowed. Three scans, two tiers:

* runtime Python: a throwaway environment from `uv sync --frozen --no-dev` (uv.lock records no licences, so the
  installed dist-info METADATA is what Trivy reads) -- strict list;
* runtime npm: `ui/package-lock.json` production packages, licences read from `ui/node_modules` -- strict list;
* dev tools: `.venv` (if present) and the npm dev packages -- strict list plus `[dev] extra_allowed`.

With `--image NAME` it checks the Python and Node packages inside a built image instead (runtime tier). The image's
operating-system packages (Debian dpkg, Alpine apk) are separate programs shipped side by side, not linked into the
project, so they are counted but not gated; docs/licensing.md explains.

A package Trivy finds no licence for, or reports as something unclassifiable, fails unless an `[[exceptions]]` entry
names it with a reason; that applies to the source scans only. An exception may also list `accepted` ids that are
allowed for that one package and declared string only (a recorded decision, never a global allowance).
`--image` mode judges only the licences Trivy finds in the image; the missing-licence checks run on the source scan,
which installs the same lockfiles.
Exit 1 with one line per problem, 0 when clean. Stdlib only (plus `uv` and Trivy or Docker).
Usage: python3 deploy/license-check.py [--root DIR] [--image NAME ...]
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RUNTIME, DEV = "runtime", "dev"


@dataclass(frozen=True)
class Entry:
    """One declared licence of one package, as Trivy reports it."""

    tier: str
    ecosystem: str  # "python" or "npm"
    package: str
    declared: str
    where: str = ""


# ---- SPDX expressions -------------------------------------------------------------------------------------------


def eval_expression(expr: str, ok: Callable[[str], bool]) -> bool:
    """Evaluate an SPDX licence expression: AND needs both sides, OR either, `X WITH exception` is judged as X."""
    tokens = re.findall(r"\(|\)|[^\s()]+", expr)
    pos = 0

    def peek() -> str:
        return tokens[pos].upper() if pos < len(tokens) else ""

    def or_expr() -> bool:
        nonlocal pos
        value = and_expr()
        while peek() == "OR":
            pos += 1
            value = and_expr() or value  # always consume the right operand
        return value

    def and_expr() -> bool:
        nonlocal pos
        value = atom()
        while peek() == "AND":
            pos += 1
            value = atom() and value
        return value

    def atom() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            return False
        tok = tokens[pos]
        pos += 1
        if tok == "(":
            value = or_expr()
            if peek() == ")":
                pos += 1
            return value
        value = ok(tok)
        if peek() == "WITH":
            pos += 2  # the exception id does not change compatibility
        return value

    result = or_expr()
    return result and pos == len(tokens)


# ---- policy -----------------------------------------------------------------------------------------------------


def load_policy(path: Path) -> dict:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def evaluate(entries: list[Entry], policy: dict) -> list[str]:
    """One problem line per entry whose licence the policy does not allow."""
    runtime = set(policy["runtime"]["allowed"])
    dev = runtime | set(policy.get("dev", {}).get("extra_allowed", []))
    aliases = policy.get("aliases", {})
    exceptions = {(e["ecosystem"], e["package"].lower()): e for e in policy.get("exceptions", [])}
    problems = []
    for entry in entries:
        allowed = runtime if entry.tier == RUNTIME else dev
        declared = entry.declared
        exc = exceptions.get((entry.ecosystem, entry.package.lower()))
        if exc is not None and exc["declared"] == declared:
            declared = exc["license"]
            # `accepted`: ids allowed for this one package only, after a recorded decision (security/licenses.toml)
            allowed = allowed | set(exc.get("accepted", []))
        else:
            declared = aliases.get(declared, declared)
        if not eval_expression(declared, lambda lic, allowed=allowed: lic in allowed):
            problems.append(
                f"{entry.tier} {entry.ecosystem} package {entry.package}: licence {entry.declared!r} is not allowed "
                f"(security/licenses.toml); add it only after checking AGPL-3.0 compatibility"
                + (f" [{entry.where}]" if entry.where else "")
            )
    return problems


# ---- Trivy ------------------------------------------------------------------------------------------------------


def trivy_version(root: Path) -> str:
    match = re.search(r"^TRIVY_VERSION\s*:?=\s*(\S+)", (root / "Makefile").read_text(), re.MULTILINE)
    if not match:
        raise SystemExit("cannot find TRIVY_VERSION in the Makefile")
    return match.group(1)


def run_trivy(root: Path, args: list[str], mount: Path | None = None, socket: bool = False) -> dict:
    """Run `trivy <args>` (JSON) with the local binary, else the pinned Docker image; return the parsed report."""
    full = [*args, "--scanners", "license", "--format", "json", "--quiet"]
    if shutil.which("trivy"):
        cmd = ["trivy", *full]
    else:
        cmd = ["docker", "run", "--rm", "-v", "trivy-cache:/root/.cache/"]
        for path in {root, mount} - {None}:
            cmd += ["-v", f"{path}:{path}"]
        if socket:
            cmd += ["-v", "/var/run/docker.sock:/var/run/docker.sock"]
        cmd += ["-w", str(mount or root), f"aquasec/trivy:{trivy_version(root)}", *full]
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=root)  # noqa: S603 -- fixed argv, no shell
    if done.returncode != 0:
        raise SystemExit(f"trivy failed ({done.returncode}): {done.stderr.strip()[-500:]}")
    return json.loads(done.stdout)


def entries_from(report: dict, tier: str, ecosystem: str | None = None) -> list[Entry]:
    """Licence entries from the report's `license` results; ecosystem from the result target when not given."""
    found = []
    for result in report.get("Results") or []:
        if result.get("Class") != "license":
            continue
        eco = ecosystem or {"Python": "python", "Node.js": "npm"}.get(result["Target"])
        if eco is None:
            continue
        for lic in result.get("Licenses") or []:
            found.append(Entry(tier, eco, lic["PkgName"], lic["Name"], lic.get("FilePath", "")))
    return found


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def missing_python(site_packages: Path, entries: list[Entry], project: str = "voiceintake") -> list[str]:
    """Installed distributions (other than the project itself) for which Trivy found no licence at all."""
    seen = {norm(e.package) for e in entries} | {norm(project)}
    problems = []
    for dist in sorted(site_packages.glob("*.dist-info")):
        name = dist.name.removesuffix(".dist-info").rsplit("-", 1)[0]
        if norm(name) not in seen:
            problems.append(f"python package {name}: no licence found in {dist.name}/METADATA")
    return problems


def missing_npm(ui: Path) -> list[str]:
    """Installed npm packages (per package-lock.json) whose own package.json declares no licence.

    Trivy reports npm licences by name only (every entry has FilePath `package-lock.json`, no version), so a licensed
    `node_modules/x` would hide an unlicensed `node_modules/p/node_modules/x`; each installed copy is read instead.
    """
    lock = json.loads((ui / "package-lock.json").read_text())
    problems = []
    for key, meta in lock["packages"].items():
        manifest = ui / key / "package.json"
        if not key or meta.get("link") or not manifest.is_file():
            continue  # root, workspace links and optional platform packages that are not installed here
        package = json.loads(manifest.read_text())
        if not (package.get("license") or package.get("licenses")):
            name = meta.get("name") or key.rsplit("node_modules/", 1)[-1]
            problems.append(f"npm package {name}: no licence found in {key}/package.json")
    return problems


# ---- scans ------------------------------------------------------------------------------------------------------


def scan_source(root: Path) -> tuple[list[Entry], list[str], dict[str, int]]:
    """Entries, coverage problems and counts for the Python and npm trees of the checkout."""
    entries: list[Entry] = []
    problems: list[str] = []
    counts: dict[str, int] = {}
    ui = root / "ui"

    with tempfile.TemporaryDirectory(prefix="vi-license-") as tmp:
        env = Path(tmp) / "venv"
        sync = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            [
                shutil.which("uv") or "uv",
                "sync",
                "--frozen",
                "--no-dev",
                "--extra",
                "compare",  # vi-compare ships it; image mode judges licences but not missing metadata
                "--no-install-project",
                "--project",
                str(root),
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)},
        )
        if sync.returncode != 0:
            raise SystemExit(f"uv sync failed: {sync.stderr.strip()[-500:]}")
        rt_py = entries_from(run_trivy(root, ["rootfs", str(env)], mount=env), RUNTIME, "python")
        sites = list(env.glob("lib/python*/site-packages"))
        problems += missing_python(sites[0], rt_py) if sites else ["runtime Python environment has no site-packages"]
        entries += rt_py
        counts["runtime python"] = len({e.package for e in rt_py})

    dev_venv = root / ".venv"
    if dev_venv.is_dir():
        all_py = entries_from(run_trivy(root, ["rootfs", str(dev_venv)]), DEV, "python")
        rt_names = {e.package for e in entries}
        dev_py = [e for e in all_py if e.package not in rt_names]
        sites = list(dev_venv.glob("lib/python*/site-packages"))
        problems += missing_python(sites[0], all_py) if sites else []
        entries += dev_py
        counts["dev python"] = len({e.package for e in dev_py})

    if not (ui / "node_modules").is_dir():
        problems.append("ui/node_modules is missing: run `npm ci` in ui/ first (npm licences are read from there)")
    else:
        rt_npm = entries_from(run_trivy(root, ["fs", "ui"]), RUNTIME, "npm")
        all_npm = entries_from(run_trivy(root, ["fs", "--include-dev-deps", "ui"]), DEV, "npm")
        rt_keys = {(e.package, e.declared) for e in rt_npm}
        dev_npm = [e for e in all_npm if (e.package, e.declared) not in rt_keys]
        problems += missing_npm(ui)
        entries += rt_npm + dev_npm
        counts["runtime npm"] = len({e.package for e in rt_npm})
        counts["dev npm"] = len({e.package for e in dev_npm})
    return entries, problems, counts


def scan_image(root: Path, image: str) -> tuple[list[Entry], dict[str, int]]:
    report = run_trivy(root, ["image", image], socket=True)
    entries = entries_from(report, RUNTIME)
    counts = {f"{image} {eco}": len({e.package for e in entries if e.ecosystem == eco}) for eco in ("python", "npm")}
    for result in report.get("Results") or []:
        if result.get("Class") == "license" and result["Target"] == "OS Packages":
            counts[f"{image} OS packages (not gated)"] = len({lic["PkgName"] for lic in result.get("Licenses") or []})
    return entries, counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--image", action="append", default=[], help="check a built image instead of the source tree")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    policy = load_policy(root / "security" / "licenses.toml")

    entries: list[Entry] = []
    problems: list[str] = []
    counts: dict[str, int] = {}
    if args.image:
        for image in args.image:
            found, image_counts = scan_image(root, image)
            entries += found
            counts.update(image_counts)
    else:
        entries, problems, counts = scan_source(root)
    problems += evaluate(entries, policy)

    for key, value in counts.items():
        print(f"license-check: {key}: {value} packages")
    for line in problems:
        print(f"license-check: {line}", file=sys.stderr)
    if problems:
        return 1
    print("license-check: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
