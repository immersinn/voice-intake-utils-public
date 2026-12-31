#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Build the public snapshot of COMMIT into OUT and scan it for secrets. Exit 0 only when both pass. Nothing is pushed.
#   deploy/publish/check-snapshot.sh OUT COMMIT
# The one place that does both: `make public-snapshot`, security.yml (every ready pull request) and publish-public.yml call it.
# gitleaks runs with its default rules and none of this repository's exceptions: its own config, no `gitleaks:allow` comments,
# no .gitleaksignore. Without a gitleaks binary it uses the Docker image named in GITLEAKS_IMAGE (the Makefile sets it).
set -euo pipefail

[ $# -eq 2 ] || { echo "usage: check-snapshot.sh OUT COMMIT" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
python3 -I "$here/build_snapshot.py" "$1" --commit "$2"
out=$(cd "$1" && pwd)

# scan DIR [ARG...]
scan() {
  local dir=$1
  shift
  local flags=(dir --ignore-gitleaks-allow --redact --no-banner --exit-code 1 "$@")
  if command -v gitleaks >/dev/null 2>&1; then
    gitleaks "${flags[@]}" --config "$here/gitleaks.toml" --gitleaks-ignore-path "$out/no-ignore-file" "$dir"
  else
    docker run --rm -v "$dir:/snapshot:ro" -v "$here/gitleaks.toml:/gitleaks.toml:ro" -w /snapshot \
      "${GITLEAKS_IMAGE:?no gitleaks binary; set GITLEAKS_IMAGE to use Docker}" \
      "${flags[@]}" --config /gitleaks.toml --gitleaks-ignore-path /no-ignore-file /snapshot
  fi
}
scan "$out/tree"

# The default rules skip some files by path (package-lock.json, SVG, gitleaks.toml). Scan copies whose names say nothing:
# N.txt is line N of file-list.txt.
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/files"
n=0
while IFS= read -r path; do
  n=$((n + 1))
  cp -- "$out/tree/$path" "$work/files/$n.txt"
done < "$out/file-list.txt"
[ "$n" -gt 0 ] || { echo "check-snapshot: no file to scan" >&2; exit 1; }
if ! scan "$work/files" --report-format json --report-path - > "$work/report.json"; then
  echo "check-snapshot: secrets found under neutral file names (or the scan failed):" >&2
  python3 -I - "$work/report.json" "$out/file-list.txt" >&2 <<'PY' || true
import json, pathlib, sys

names = pathlib.Path(sys.argv[2]).read_text().splitlines()
for hit in json.loads(pathlib.Path(sys.argv[1]).read_text()):
    print(f"{names[int(pathlib.Path(hit['File']).stem) - 1]}: {hit['RuleID']}")
PY
  exit 1
fi
