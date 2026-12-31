#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# First-time setup check for VoiceIntake. Read-only; never prints a value from .env.
#   preflight.sh
# One line per check: "ok", "missing" (needed before the step named) or "!!" (look at it). Exit 0 always.
set -uo pipefail

case "${1:-}" in
  -h | --help) sed -n '3,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) echo "preflight: takes no arguments" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "$ROOT" || exit 1

ok() { echo "ok       $1"; }
miss() { echo "missing  $1 -> $2"; }
warn() { echo "!!       $1 -> $2"; }

echo "== tools (checkout: $ROOT)"
if command -v docker >/dev/null 2>&1; then
  if v="$(docker compose version --short 2>/dev/null)"; then
    major="${v#v}"; major="${major%%.*}"
    case "$major" in '' | *[!0-9]*) warn "docker compose $v" "unrecognised version; Compose v2 or newer is needed" ;;
      *) [ "$major" -ge 2 ] && ok "docker compose $v" || warn "docker compose $v" "Compose v2 or newer is needed" ;; esac
  else
    miss "docker compose plugin" "install Docker Engine with the Compose v2 plugin"
  fi
  docker info >/dev/null 2>&1 && ok "docker daemon reachable" || warn "docker daemon not reachable" "start Docker, and add your user to the docker group"
else
  miss "docker" "install Docker Engine with the Compose v2 plugin"
fi
command -v make >/dev/null 2>&1 && ok "make" || miss "make" "install make (build-essential)"
command -v uv >/dev/null 2>&1 && ok "uv $(uv --version 2>/dev/null | cut -d' ' -f2)" || miss "uv" "only needed to develop; https://docs.astral.sh/uv/"
if command -v node >/dev/null 2>&1; then
  nv="$(node --version 2>/dev/null)"; nv="${nv#v}"; nmaj="${nv%%.*}"; nmin="${nv#*.}"; nmin="${nmin%%.*}"
  case "$nmaj$nmin" in
    '' | *[!0-9]*) warn "node $nv" "unrecognised version; ui/package.json wants >=22.12 (only needed to develop)" ;;
    *) if [ "$nmaj" -gt 22 ] || { [ "$nmaj" -eq 22 ] && [ "$nmin" -ge 12 ]; }; then
         ok "node $nv (ui/package.json wants >=22.12; only needed to develop)"
       else
         warn "node $nv" "too old: ui/package.json wants >=22.12; use the dev container or fnm/nvm (only needed to develop)"
       fi ;;
  esac
else
  miss "node" "only needed to develop the UI (>=22.12)"
fi
command -v openssl >/dev/null 2>&1 && ok "openssl (for POSTGRES_PASSWORD)" || miss "openssl" "any 32-character random string will do"

echo "== host trigger"
if state="$(systemctl --user is-system-running 2>/dev/null)"; then
  case "$state" in running | degraded) ok "systemd user session: $state" ;; *) warn "systemd user session: $state" "wait for it to finish starting" ;; esac
else
  miss "systemd user session" "needed only for make host-install; without it run vi transfer by hand"
fi

echo "== .env (keys only, no values)"
if [ -e .env ]; then
  ok ".env exists"
  for k in POSTGRES_PASSWORD HOST_UID HOST_GID DEVICE_MOUNT_ROOT DEVICE_LABEL; do
    grep -qE "^$k=.+" .env && ok "$k set" || warn "$k empty or absent" "set it in .env"
  done
  grep -qE '^ANTHROPIC_API_KEY=.+' .env && ok "ANTHROPIC_API_KEY set" || warn "ANTHROPIC_API_KEY empty" "you type it into .env yourself; blank means tag jobs fail"
  mroot="$(grep -E '^DEVICE_MOUNT_ROOT=' .env | tail -n1 | cut -d= -f2- | tr -d "\"'")"
  [ -n "$mroot" ] && { [ -d "$mroot" ] && ok "DEVICE_MOUNT_ROOT exists" || warn "DEVICE_MOUNT_ROOT directory not found" "check the path; it may only exist while a drive is mounted"; }
else
  miss ".env" "cp -n .env.example .env, then follow the skill"
fi

echo "== clone"
[ -f deploy/compose.yaml ] && ok "deploy/compose.yaml" || warn "deploy/compose.yaml" "run from a VoiceIntake clone"
[ -d logs/otel ] && ok "logs/otel exists" || miss "logs/otel" "mkdir -p logs/otel"
[ -d .venv ] && ok ".venv (uv sync done)" || miss ".venv" "uv sync, only to develop"
