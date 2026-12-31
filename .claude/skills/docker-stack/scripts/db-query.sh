#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run ONE read-only SQL statement against the stack's postgres container.
#   db-query.sh [--table] "SELECT ..."
# Output is tuples-only, unaligned (-tA) by default; --table gives aligned output with headers.
# Three guards, because a skill grant approves this script with any arguments:
#   1. the statement must start with SELECT, WITH, SHOW, EXPLAIN or TABLE, hold no ';' except a trailing one, and not
#      name set_config, a function that runs SQL text (query_to_*, cursor_to_*, ts_stat) or use a U& escape;
#   2. psql runs with default_transaction_read_only=on, so a write that passes (1) fails with "read-only transaction";
#   3. the statement runs as the predefined role pg_read_all_data, not as POSTGRES_USER (a superuser): it can read every
#      table but not read server files, signal other backends or call other superuser-only functions.
# The login is still the superuser, so a crafted statement could switch back: the guards stop accidents, not a determined
# caller, and the docker-stack skill does not pre-approve this script.
# POSTGRES_USER and POSTGRES_DB come from .env (defaults voiceintake); nothing else is read or printed.
set -euo pipefail

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; }

flags=(-tA)
sql=""
for arg in "$@"; do
  case "$arg" in
    -h | --help) usage; exit 0 ;;
    --table) flags=() ;;
    *)
      [ -z "$sql" ] || { echo "db-query: give exactly one statement" >&2; exit 2; }
      sql="$arg"
      ;;
  esac
done
[ -n "$sql" ] || { usage >&2; exit 2; }

# One trailing semicolon is fine; any other ';' means a second statement (or a literal: rewrite it without one).
stmt="${sql%"${sql##*[![:space:]]}"}"
stmt="${stmt%;}"
case "$stmt" in
  *\;*) echo "db-query: one statement only, no ';' inside it" >&2; exit 2 ;;
esac
first=""
if [[ "$stmt" =~ ^[[:space:]]*([A-Za-z]+) ]]; then first="${BASH_REMATCH[1],,}"; fi
case "$first" in
  select | with | show | explain | table) ;;
  *) echo "db-query: refused: only SELECT, WITH, SHOW, EXPLAIN and TABLE statements are allowed" >&2; exit 2 ;;
esac
case "${stmt,,}" in
  *set_config* | *query_to_* | *cursor_to_* | *ts_stat* | *'u&'*)
    echo "db-query: refused: set_config, functions that run SQL text and U& escapes are not allowed" >&2; exit 2 ;;
esac

# shellcheck source=lib.sh disable=SC1091
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

dc exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres \
  psql -X -q -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$PG_DB" "${flags[@]}" -c 'SET ROLE pg_read_all_data' -c "$stmt"
