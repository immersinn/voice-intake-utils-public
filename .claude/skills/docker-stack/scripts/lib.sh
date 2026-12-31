# SPDX-License-Identifier: AGPL-3.0-or-later
# Shared helpers for the docker-stack scripts. Sourced, not run: use status.sh, db-query.sh or logs.sh.
# Sets ROOT (the checkout that holds the live stack's .env), changes into it and defines dc, dotenv_value, psql_user, psql_db.
# shellcheck shell=bash

ROOT="$(git rev-parse --show-toplevel)"
if [ ! -f "$ROOT/.env" ]; then
  # A worktree has no .env (it is git-ignored). The live stack was started from the main checkout, so use that one.
  MAIN="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")"
  if [ -f "$MAIN/.env" ]; then
    echo "note: no .env in $ROOT; using the main checkout $MAIN" >&2
    ROOT="$MAIN"
  else
    echo ".env not found in $ROOT or $MAIN" >&2
    exit 1
  fi
fi
cd "$ROOT" || exit 1

# The canonical invocation from SKILL.md.
dc() { docker compose -f deploy/compose.yaml --env-file .env "$@"; }

# One key from .env, without printing the file. A missing key gives an empty string (grep exits 1 under pipefail);
# an `export ` prefix, a CR (CRLF files) and surrounding quotes are stripped.
dotenv_value() {
  local v
  v="$( (grep -E "^(export[[:space:]]+)?$1=" .env || true) | tail -n1 | cut -d= -f2- | tr -d '\r')"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}
PG_USER="$(dotenv_value POSTGRES_USER)"; PG_USER="${PG_USER:-voiceintake}"
PG_DB="$(dotenv_value POSTGRES_DB)"; PG_DB="${PG_DB:-voiceintake}"
