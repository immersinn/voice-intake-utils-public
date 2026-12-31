#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Compose smoke test (task 1.2): cold start, health, restart keeps state.
#   deploy/compose-smoke.sh [--no-build]
# Run from anywhere. It always runs as its own throwaway Compose project (deploy/throwaway-stack.sh): project
# voiceintake-smoke, ports +11000, its own volumes and generated .env, so it can never reach the live stack or its data.
# SMOKE_KEEP=1 leaves the stack (and its volumes) running afterwards; VI_STACK_PORT_OFFSET changes the port offset.
set -euo pipefail

BUILD=()
for arg in "$@"; do
  case "$arg" in
    --no-build) BUILD=(--no-build) ;;
    -h | --help)
      sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

cd "$(dirname "${BASH_SOURCE[0]}")/.."
export VI_STACK_PROJECT=voiceintake-smoke
export VI_STACK_PORT_OFFSET="${VI_STACK_PORT_OFFSET:-11000}"
STACK=(bash deploy/throwaway-stack.sh)
API=$((8000 + VI_STACK_PORT_OFFSET))
UI=$((8080 + VI_STACK_PORT_OFFSET))
OTEL_HEALTH=$((13133 + VI_STACK_PORT_OFFSET))

dc() { "${STACK[@]}" compose "$@"; }

passed=()
fail() {
  echo "FAIL: $*" >&2
  exit 1
}
ok() {
  passed+=("$1")
  echo "ok: $1"
}

on_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "---- smoke test failed (exit $rc); compose logs ----" >&2
    dc logs --no-color --tail=100 >&2 || true
    rc=1
  fi
  if [ "${SMOKE_KEEP:-0}" != "1" ]; then
    "${STACK[@]}" down >&2 || true
  fi
  if [ "$rc" -eq 0 ]; then
    echo "---- smoke test passed (${#passed[@]} checks) ----"
    printf '  %s\n' "${passed[@]}"
  fi
  exit "$rc"
}
trap on_exit EXIT

# psql inside the postgres container; the generated .env keeps the .env.example defaults for user and database.
PG_USER=voiceintake
PG_DB=voiceintake
psql_q() { dc exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -tAc "$1"; }

migrate_exit_code() {
  local cid
  cid="$(dc ps -a -q migrate)"
  [ -n "$cid" ] || fail "migrate container not found"
  docker inspect -f '{{.State.ExitCode}}' "$cid"
}

check_stack() {
  local label="$1" health stats code
  [ "$(migrate_exit_code)" = "0" ] || fail "$label: migrate did not exit 0"
  ok "$label: migrate exited 0"
  health="$(curl -fsS "http://127.0.0.1:$API/api/health")" || fail "$label: GET /api/health failed"
  case "$health" in
    *'"db":"ok"'* | *'"db": "ok"'*) ok "$label: /api/health reports db ok" ;;
    *) fail "$label: unexpected health body: $health" ;;
  esac
  curl -fsS -o /dev/null "http://127.0.0.1:$OTEL_HEALTH" || fail "$label: collector health_check (:13133) failed"
  ok "$label: collector health_check"
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$UI/")" || true
  [ "$code" = "200" ] || fail "$label: ui returned HTTP $code"
  ok "$label: ui serves /"
  stats="$(curl -fsS "http://127.0.0.1:$API/api/stats")" || fail "$label: GET /api/stats failed"
  case "$stats" in
    *pipeline_stages*) ok "$label: /api/stats" ;;
    *) fail "$label: unexpected stats body: $stats" ;;
  esac
  # The ui proxies /api to the api service.
  curl -fsS "http://127.0.0.1:$UI/api/health" | grep -q 'ok' || fail "$label: ui /api proxy failed"
  ok "$label: ui proxies /api"
  [ "$(psql_q 'select count(*) from categories')" = "3" ] || fail "$label: expected the 3 seed categories"
  ok "$label: 3 seed categories"
}

echo "== cold start"
"${STACK[@]}" up "${BUILD[@]}"
check_stack "cold start"
# A marker only a persisted volume can carry across the restart (a re-created database would be re-migrated and look the same).
psql_q 'create table smoke_marker (seen_at timestamptz default now())' >/dev/null
psql_q "insert into smoke_marker default values" >/dev/null

echo "== down and up again (volumes kept)"
dc down --remove-orphans
dc up -d --wait --wait-timeout 300
check_stack "after restart"
[ "$(psql_q 'select count(*) from smoke_marker')" = "1" ] || fail "after restart: database state was not kept"
ok "after restart: database state kept (pgdata volume)"
psql_q 'drop table smoke_marker' >/dev/null
