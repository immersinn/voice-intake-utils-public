#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# One-screen status of the live stack. Read-only.
#   status.sh
# Prints: the checkout and image, `compose ps -a`, health of api, ui and collector, the migrate exit code,
# alembic_version against the head revision in src/voiceintake/db/migrations/versions/, llm_key_configured,
# and job counts by kind and status. A line starting with "!!" is something to look at.
set -euo pipefail

case "${1:-}" in
  -h | --help) sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) echo "status: takes no arguments" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh disable=SC1091
. "$SCRIPT_DIR/lib.sh"
QUERY="$SCRIPT_DIR/db-query.sh"

echo "== checkout"
echo "$ROOT on $(git rev-parse --abbrev-ref HEAD) @ $(git rev-parse --short HEAD)"
echo "vi-py image built: $(docker image inspect vi-py -f '{{.Created}}' 2>/dev/null || echo unknown)"

echo "== containers"
dc ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'

echo "== health"
# probe NAME URL: sets BODY to the response; prints "NAME: ok" or a "!!" line.
probe() {
  if BODY="$(curl -fsS -m 5 "$2" 2>/dev/null)"; then
    echo "$1: ok"
  else
    BODY=""
    echo "!! $1: not answering at $2"
  fi
}
probe api http://127.0.0.1:8000/api/health
case "$BODY" in
  *'"llm_key_configured":true'*) echo "llm_key_configured: true" ;;
  *'"llm_key_configured":false'*) echo "!! llm_key_configured: false (tag jobs fail with auth_error)" ;;
  *) echo "llm_key_configured: not reported" ;;
esac
probe ui http://127.0.0.1:8080/api/health
probe otel-collector http://127.0.0.1:13133

echo "== migrations"
cid="$(dc ps -a -q migrate)"
if [ -z "$cid" ]; then
  echo "!! migrate container not found"
else
  code="$(docker inspect -f '{{.State.ExitCode}}' "$cid")"
  if [ "$code" = 0 ]; then echo "migrate exit code: 0"; else echo "!! migrate exit code: $code"; fi
fi
applied="$("$QUERY" "select version_num from alembic_version" 2>/dev/null || true)"
versions=src/voiceintake/db/migrations/versions
revs="$( (grep -hoE "^revision *= *['\"][^'\"]+" "$versions"/*.py || true) | sed -E "s/.*['\"]//" | sort)"
downs="$( (grep -hoE "^down_revision *= *['\"][^'\"]+" "$versions"/*.py || true) | sed -E "s/.*['\"]//" | sort)"
head_rev="$(comm -23 <(printf '%s\n' "$revs") <(printf '%s\n' "$downs") | paste -sd, -)"
if [ -z "$applied" ]; then
  echo "!! alembic_version not readable (database down?); head in files: $head_rev"
elif [ "$applied" = "$head_rev" ]; then
  echo "alembic_version $applied = head in files"
else
  echo "!! alembic_version $applied, head in files $head_rev (other code than this checkout, or migrate has not run)"
fi

echo "== jobs (kind status count)"
if jobs="$("$QUERY" "select kind, status, count(*) from jobs group by 1, 2 order by 1, 2" 2>/dev/null)"; then
  if [ -n "$jobs" ]; then printf '%s\n' "$jobs" | tr '|' ' '; else echo "(no jobs)"; fi
else
  echo "!! jobs not readable"
fi
