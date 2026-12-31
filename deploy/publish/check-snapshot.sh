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
scan=(dir --ignore-gitleaks-allow --redact --no-banner --exit-code 1)
if command -v gitleaks >/dev/null 2>&1; then
  gitleaks "${scan[@]}" --config "$here/gitleaks.toml" --gitleaks-ignore-path "$out/no-ignore-file" "$out/tree"
else
  docker run --rm -v "$out:/snapshot:ro" -v "$here/gitleaks.toml:/gitleaks.toml:ro" -w /snapshot \
    "${GITLEAKS_IMAGE:?no gitleaks binary; set GITLEAKS_IMAGE to use Docker}" \
    "${scan[@]}" --config /gitleaks.toml --gitleaks-ignore-path /snapshot/no-ignore-file /snapshot/tree
fi
