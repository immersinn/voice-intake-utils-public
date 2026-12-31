#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Throwaway Compose stacks: a full VoiceIntake stack under its own Compose project, its own ports, volumes, data folders
# and fake recorder, for the live suite, Playwright, the e2e CI job, compose-smoke and the walkthrough. It never touches
# the live project `voiceintake` (refused by name) and `down` removes only what this script created for one project.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: deploy/throwaway-stack.sh [-p PROJECT] [-o OFFSET] <command> [args]

Options (before the command):
  -p PROJECT   Compose project name (default $VI_STACK_PROJECT, else voiceintake-uat). `voiceintake` is refused.
  -o OFFSET    Added to every published port (default $VI_STACK_PORT_OFFSET, else 10000; pick another to run two stacks).
               `up` and `ports` refuse an offset that puts a port in the kernel's ephemeral range (32768 and up on
               Linux), where an outgoing connection can take the port first; 10000 to 13000 are in use.

Commands:
  up [--no-build] [--env KEY=VALUE]... [--env-file FILE] [--fixtures DIR] [--jaeger]
        Create .throwaway/PROJECT/ (generated .env, data folders, fake recorder), start the stack and wait for health.
        --env / --env-file add lines to the generated .env (they replace the same key from .env.example), for example
        STT_ENGINE=fake LLM_PROVIDER=fake VI_ALLOW_FAKES=true FAKE_FIXTURES=/app/fixtures/fixtures.json. $VI_STACK_ENV
        (newline separated KEY=VALUE) is read too. --fixtures DIR is mounted read-only at /app/fixtures in api,
        worker and cli (default: an empty folder). The speech model is baked into the worker image, so there is no model
        cache to fill.
        The comparison model cache is $VI_COMPARE_STT_CACHE if set, else .throwaway/compare-model-cache (also kept by `down`);
        the comparisons/ folder is under the project's data folder, so the real comparisons/ is never mounted.
  seed [FILE...]
        Copy FILE... (default: the first committed recording, tests/fixtures/audio/01a1e1b3-….mp3) into the fake recorder's REC_FILE/FOLDER_A/ and run the real
        `vi transfer --device` for it in the cli container.
  seed --tree DIR
        Copy DIR/REC_FILE/ (several folders, as on the real recorder) over the fake recorder's REC_FILE/, then transfer.
  transfer
        Run the real `vi transfer --device` for the fake recorder in the cli container, without copying anything onto it.
  wait [--timeout SECONDS] [--min-recordings N] [--allow-failed]
        Poll /api/stats until at least N recordings (default 1) exist and no job is queued or running. Exit 1 on timeout,
        or when a recording failed unless --allow-failed.
  cli ARGS...     Run `vi ARGS...` in the project's cli container.
  compose ARGS... Run `docker compose ARGS...` for this project (same files, env and project name).
  env             Print `export` lines for test runners: E2E_BASE_URL, VI_LIVE_API, VI_LIVE_DATA_ROOT, ...
                  Use: eval "$(deploy/throwaway-stack.sh env)"
  ports           Print the published host ports, after the ephemeral-range check (nothing is started).
  down            Stop the project, remove its containers, network and volumes (down -v), its images and .throwaway/PROJECT/.
EOF
}

die() {
  echo "throwaway-stack: $*" >&2
  exit 1
}

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${VI_STACK_PROJECT:-voiceintake-uat}"
OFFSET="${VI_STACK_PORT_OFFSET:-10000}"

while getopts ":p:o:h" opt; do
  case "$opt" in
    p) PROJECT="$OPTARG" ;;
    o) OFFSET="$OPTARG" ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ $# -ge 1 ] || { usage >&2; exit 2; }
CMD="$1"
shift

case "$PROJECT" in
  voiceintake | voiceintake_* ) die "refusing project '$PROJECT': that name is the live stack" ;;
esac
[[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "project name must match [a-z0-9][a-z0-9_-]*, got '$PROJECT'"
[[ "$OFFSET" =~ ^[0-9]+$ ]] || die "port offset must be a number, got '$OFFSET'"

THROWAWAY="$ROOT/.throwaway"
STATE="$THROWAWAY/$PROJECT"
DATA="$STATE/data"
DEVICE_ROOT="$STATE/device"
DEVICE_LABEL="FAKEREC"
STACK_ENV="$STATE/stack.env"
SVC_ENV="$STATE/.env"
BASE_FILE="$ROOT/deploy/compose.yaml"
OVERRIDE_FILE="$ROOT/deploy/compose.throwaway.yaml"
# An extra override for this project (fresh-run's offline worker): VI_STACK_EXTRA_COMPOSE at `up`, kept in the state
# folder so every later command of the project (wait, cli, compose, down) composes the same files.
EXTRA_FILE="${VI_STACK_EXTRA_COMPOSE:-}"
if [ -z "$EXTRA_FILE" ] && [ -f "$STATE/extra-compose" ]; then EXTRA_FILE=$(cat "$STATE/extra-compose"); fi
EXTRA_ARGS=()
[ -z "$EXTRA_FILE" ] || EXTRA_ARGS=(-f "$EXTRA_FILE")
COMPARE_CACHE="${VI_COMPARE_STT_CACHE:-$THROWAWAY/compare-model-cache}"

port() { echo $(($1 + OFFSET)); }
API_PORT="$(port 8000)"
UI_PORT="$(port 8080)"
# Container ports published on the host, as in deploy/compose.yaml: postgres, api, ui, OTLP, collector health, Jaeger.
PUBLISHED=(5432 8000 8080 4318 13133 16686)

# Every published port must sit below the kernel's ephemeral range. Ports in it are handed out to outgoing connections,
# so a stack bound there fails at random with "address already in use" (CI, 2026-11-23: 38080).
check_ports() {
  local low p
  low="$(cut -f1 /proc/sys/net/ipv4/ip_local_port_range 2>/dev/null || true)"
  [[ "$low" =~ ^[0-9]+$ ]] || low=32768
  for p in "${PUBLISHED[@]}"; do
    (($(port "$p") < low)) ||
      die "offset $OFFSET puts host port $(port "$p") in the ephemeral range (from $low); keep every port below $low (offset at most $((low - 1 - 16686)))"
  done
}

cmd_ports() {
  check_ports
  local p
  for p in "${PUBLISHED[@]}"; do echo "$p -> 127.0.0.1:$(port "$p")"; done
}

dc() {
  docker compose -p "$PROJECT" -f "$BASE_FILE" -f "$OVERRIDE_FILE" "${EXTRA_ARGS[@]}" --env-file "$SVC_ENV" --env-file "$STACK_ENV" "$@"
}

need_state() { [ -f "$STACK_ENV" ] || die "no stack for project '$PROJECT' (run: deploy/throwaway-stack.sh -p $PROJECT up)"; }

# Value of KEY in a dotenv file ('' when absent).
env_value() { (grep -E "^$2=" "$1" || true) | tail -n1 | cut -d= -f2-; }

write_env() {
  local -a extras=("$@")
  local password
  password="$(env_value "$SVC_ENV" POSTGRES_PASSWORD 2>/dev/null || true)"
  [ -n "$password" ] || password="$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  local -a lines=(
    "POSTGRES_PASSWORD=$password"
    "HOST_UID=$(id -u)"
    "HOST_GID=$(id -g)"
    "DEVICE_MOUNT_ROOT=$DEVICE_ROOT"
    "DEVICE_LABEL=$DEVICE_LABEL"
    "TZ=UTC"
    "${extras[@]}"
  )
  local keys=""
  local line
  for line in "${lines[@]}"; do keys+="${line%%=*}"$'\n'; done
  {
    # The example first, minus every key set below, then the generated lines (so a key is never defined twice).
    awk -v keys="$keys" 'BEGIN { n = split(keys, a, "\n"); for (i = 1; i <= n; i++) skip[a[i]] = 1 }
      /^[A-Za-z_][A-Za-z0-9_]*=/ { k = $0; sub(/=.*/, "", k); if (k in skip) next } { print }' "$ROOT/.env.example"
    echo "# --- generated by deploy/throwaway-stack.sh for project $PROJECT ---"
    printf '%s\n' "${lines[@]}"
  } >"$SVC_ENV.new"
  mv "$SVC_ENV.new" "$SVC_ENV"
  chmod 600 "$SVC_ENV"
}

write_stack_env() {
  local fixtures="$1"
  {
    echo "VI_DATA_ROOT=$DATA"
    echo "VI_ENV_FILE=$SVC_ENV"
    echo "VI_COMPARISONS_ROOT=$DATA/comparisons"
    echo "VI_COMPARE_CACHE=$COMPARE_CACHE"
    echo "VI_IMAGE_PY=vi-py:$PROJECT"
    echo "VI_IMAGE_WORKER=vi-worker:$PROJECT"
    echo "VI_IMAGE_UI=vi-ui:$PROJECT"
    echo "VI_IMAGE_COMPARE=vi-compare:$PROJECT"
    echo "VI_PORT_POSTGRES=$(port 5432)"
    echo "VI_PORT_API=$API_PORT"
    echo "VI_PORT_UI=$UI_PORT"
    echo "VI_PORT_OTLP=$(port 4318)"
    echo "VI_PORT_OTEL_HEALTH=$(port 13133)"
    echo "VI_PORT_JAEGER=$(port 16686)"
    echo "VI_FIXTURES_DIR=$fixtures"
    echo "VI_STACK_PORT_OFFSET=$OFFSET"
  } >"$STACK_ENV"
}

cmd_up() {
  check_ports
  local build=(--build) fixtures="" jaeger=0
  local -a extras=()
  if [ -n "${VI_STACK_ENV:-}" ]; then
    while IFS= read -r l; do [ -z "$l" ] || extras+=("$l"); done <<<"$VI_STACK_ENV"
  fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --no-build) build=() ;;
      --jaeger) jaeger=1 ;;
      --env) [[ "${2:-}" == *=* ]] || die "--env needs KEY=VALUE"; extras+=("$2"); shift ;;
      --env-file)
        [ -f "${2:-}" ] || die "--env-file: no such file '${2:-}'"
        while IFS= read -r l; do
          [[ "$l" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] && extras+=("$l")
        done <"$2"
        shift
        ;;
      --fixtures) [ -d "${2:-}" ] || die "--fixtures: no such directory '${2:-}'"; fixtures="$(cd "$2" && pwd)"; shift ;;
      *) die "up: unknown argument '$1'" ;;
    esac
    shift
  done
  command -v docker >/dev/null || die "docker is not on PATH"
  mkdir -p "$STATE" "$DATA/raw-data" "$DATA/transcriptions" "$DATA/comparisons" "$DATA/logs/otel" "$COMPARE_CACHE" \
    "$DEVICE_ROOT/$DEVICE_LABEL/REC_FILE/FOLDER_A"
  [ -n "$fixtures" ] || { fixtures="$STATE/fixtures"; mkdir -p "$fixtures"; }
  if [ -n "$EXTRA_FILE" ]; then printf '%s\n' "$EXTRA_FILE" >"$STATE/extra-compose"; else rm -f "$STATE/extra-compose"; fi
  write_env "${extras[@]}"
  write_stack_env "$fixtures"
  local profiles=()
  [ "$jaeger" = 1 ] && profiles=(--profile tracing)
  echo "== up: project $PROJECT, ports +$OFFSET (ui $UI_PORT, api $API_PORT), state $STATE"
  # One value per day re-runs only the images' last, OS-upgrade layer: a UAT stack is at most a day behind Debian and
  # Alpine fixes, and a second start the same day comes from cache and works offline (round 5 F5, user 2026-11-27)
  export VI_OS_REFRESH="${VI_OS_REFRESH:-$(date +%Y-%m-%d)}"
  dc "${profiles[@]}" up -d "${build[@]}" --wait --wait-timeout 300
  echo "== up: ready (UI http://127.0.0.1:$UI_PORT, API http://127.0.0.1:$API_PORT)"
}

cmd_cli() {
  need_state
  dc --profile tools run --rm -T cli vi "$@"
}

cmd_seed() {
  need_state
  local rec="$DEVICE_ROOT/$DEVICE_LABEL/REC_FILE" f
  if [ "${1:-}" = "--tree" ]; then
    # A whole recorder tree: TREE/REC_FILE/<folder>/<files> is copied over the fake recorder's REC_FILE/.
    [ $# -eq 2 ] || die "seed --tree takes exactly one directory"
    [ -d "$2/REC_FILE" ] || die "seed --tree: '$2' has no REC_FILE/ folder"
    mkdir -p "$rec"
    cp -R "$2/REC_FILE/." "$rec/"
  else
    local -a files=("$@")
    if [ ${#files[@]} -eq 0 ]; then files=("$ROOT/tests/fixtures/audio/01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3"); fi
    local dest="$rec/FOLDER_A"
    mkdir -p "$dest"
    for f in "${files[@]}"; do
      [ -f "$f" ] || die "seed: no such file '$f' (the public copy has no recordings: name your own file)"
      cp "$f" "$dest/"
    done
  fi
  # The cli container bind-mounts DEVICE_MOUNT_ROOT at the same path, so the host path is the container path.
  dc --profile tools run --rm -T cli vi transfer --device "$DEVICE_ROOT/$DEVICE_LABEL"
}

cmd_transfer() {
  need_state
  dc --profile tools run --rm -T cli vi transfer --device "$DEVICE_ROOT/$DEVICE_LABEL"
}

cmd_wait() {
  need_state
  local timeout=900 min=1 allow_failed=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --timeout) timeout="${2:?}"; shift ;;
      --min-recordings) min="${2:?}"; shift ;;
      --allow-failed) allow_failed=1 ;;
      *) die "wait: unknown argument '$1'" ;;
    esac
    shift
  done
  local deadline=$((SECONDS + timeout)) stats verdict
  while [ "$SECONDS" -lt "$deadline" ]; do
    stats="$(curl -fsS "http://127.0.0.1:$API_PORT/api/stats" 2>/dev/null || true)"
    if [ -n "$stats" ]; then
      verdict="$(python3 -c '
import json, sys
s = json.loads(sys.argv[1])
total = sum(s["pipeline_stages"].values())
print(("busy" if s["active_jobs"] or total < int(sys.argv[2]) else "idle"), s["pipeline_stages"].get("failed", 0))
' "$stats" "$min")" || verdict="busy 0"
      case "$verdict" in
        idle*)
          echo "== wait: idle; stages: $stats"
          if [ "${verdict#idle }" != "0" ] && [ "$allow_failed" != 1 ]; then die "wait: ${verdict#idle } recording(s) failed"; fi
          return 0
          ;;
      esac
    fi
    sleep 5
  done
  die "wait: timed out after ${timeout}s; last stats: ${stats:-none}"
}

cmd_env() {
  need_state
  cat <<EOF
export VI_STACK_PROJECT='$PROJECT'
export E2E_BASE_URL='http://127.0.0.1:$UI_PORT'
export VI_LIVE_API='http://127.0.0.1:$API_PORT'
export VI_LIVE_JAEGER='http://127.0.0.1:$(port 16686)'
export VI_LIVE_DATA_ROOT='$DATA'
export VI_LIVE_COMPOSE_PROJECT='$PROJECT'
export VI_LIVE_COMPOSE_FILES='$BASE_FILE:$OVERRIDE_FILE${EXTRA_FILE:+:$EXTRA_FILE}'
export VI_LIVE_COMPOSE_ENV_FILES='$SVC_ENV:$STACK_ENV'
export VI_LIVE_THROWAWAY=1
EOF
}

cmd_down() {
  # Always from a minimal env, so it works with a half-created or missing state; it can only address this project.
  # The project's extra override (fresh-run's `offline` network) is composed too, so `down` removes what it declares.
  VI_ENV_FILE=/dev/null POSTGRES_PASSWORD=x \
    docker compose -p "$PROJECT" -f "$BASE_FILE" "${EXTRA_ARGS[@]}" --profile tools --profile tracing --profile compare \
    down -v --remove-orphans
  # A network of this project left by a half-created state or an override it no longer remembers (Copilot on PR 52).
  docker network ls -q --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker network rm >/dev/null || true
  if [ "${VI_STACK_KEEP_IMAGES:-0}" != 1 ]; then
    docker image rm "vi-py:$PROJECT" "vi-worker:$PROJECT" "vi-ui:$PROJECT" "vi-compare:$PROJECT" >/dev/null 2>&1 || true
  fi
  case "$STATE" in
    "$THROWAWAY"/*) rm -rf -- "$STATE" ;;
    *) die "refusing to remove '$STATE'" ;;
  esac
  echo "== down: project $PROJECT removed"
}

case "$CMD" in
  up) cmd_up "$@" ;;
  seed) cmd_seed "$@" ;;
  transfer) cmd_transfer ;;
  wait) cmd_wait "$@" ;;
  cli) cmd_cli "$@" ;;
  compose) need_state; dc "$@" ;;
  env) cmd_env ;;
  ports) cmd_ports ;;
  down) cmd_down ;;
  help) usage ;;
  *) usage >&2; exit 2 ;;
esac
