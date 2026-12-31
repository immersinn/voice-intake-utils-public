#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Install the VoiceIntake host trigger (systemd user units, design D3 / task 4.8).
#   deploy/install-host.sh [--dry-run] [--uninstall] [-h|--help]
# Reads DEVICE_MOUNT_ROOT, DEVICE_LABEL and TRIGGER_POLL_S from <repo>/.env (defaults from .env.example).
set -euo pipefail

DRY_RUN=0
UNINSTALL=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h | --help)
      sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PATH_UNIT="voiceintake-transfer.path"
SERVICE_UNIT="voiceintake-transfer.service"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

# Dotenv value syntax as Compose and pydantic read it: a quoted value keeps everything inside the quotes (a `#` too);
# an unquoted value ends at a ` #` comment; whitespace is trimmed.
parse_dotenv_value() {
  local v="$1" q
  v="${v#"${v%%[![:space:]]*}"}"
  case "$v" in
    \"*\" | \'*\')
      if [ "${#v}" -ge 2 ]; then
        q="${v:0:1}"
        if [[ "$v" =~ ^$q([^$q]*)$q([[:space:]]+#.*)?$ ]]; then
          printf '%s\n' "${BASH_REMATCH[1]}"
          return
        fi
      fi
      ;;
  esac
  v="${v%%[[:space:]]#*}"
  v="${v%"${v##*[![:space:]]}"}"
  if [[ "$v" =~ ^(\"[^\"]*\"|\'[^\']*\')$ ]]; then v="${v:1:${#v}-2}"; fi
  printf '%s\n' "$v"
}

# Value of KEY from .env, else from .env.example, else the given default. Does not source the file
# (values such as "IC RECORDER" contain spaces).
env_value() {
  local key="$1" default="$2" file line
  for file in "$PROJECT_DIR/.env" "$PROJECT_DIR/.env.example"; do
    [ -f "$file" ] || continue
    line="$(grep -E "^${key}=" "$file" | tail -n1 || true)"
    if [ -n "$line" ]; then
      parse_dotenv_value "${line#*=}"
      return
    fi
  done
  printf '%s\n' "$default"
}

if [ "$UNINSTALL" -eq 1 ]; then
  run systemctl --user disable --now "$PATH_UNIT" || true
  run systemctl --user stop "$SERVICE_UNIT" || true
  run rm -f "$UNIT_DIR/$PATH_UNIT" "$UNIT_DIR/$SERVICE_UNIT"
  run systemctl --user daemon-reload
  echo "VoiceIntake host trigger removed."
  exit 0
fi

MOUNT_ROOT="$(env_value DEVICE_MOUNT_ROOT /run/media/immersinn)"
LABEL="$(env_value DEVICE_LABEL "IC RECORDER")"
POLL_S="$(env_value TRIGGER_POLL_S 5)"
MOUNT="${MOUNT_ROOT%/}/$LABEL"

case "$POLL_S" in
  '' | *[!0-9]*)
    echo "TRIGGER_POLL_S must be a positive integer, got '$POLL_S'" >&2
    exit 1
    ;;
esac
if [ "$POLL_S" -lt 1 ]; then
  echo "TRIGGER_POLL_S must be a positive integer, got '$POLL_S'" >&2
  exit 1
fi
# Characters that would break the unit templates or the sed substitution below.
case "$MOUNT$PROJECT_DIR" in
  *'|'* | *'&'* | *\\* | *'%'* | *'$'* | *'"'* | *"'"*)
    echo "mount path or project path contains an unsupported character (| & \\ % \$ \" ')" >&2
    exit 1
    ;;
esac

# The cli container bind-mounts DEVICE_MOUNT_ROOT with rslave, which needs the host mount to be shared
# so that a recorder mounted later shows up in the container.
propagation="$(findmnt -n -o PROPAGATION --target "$MOUNT_ROOT" 2>/dev/null || findmnt -n -o PROPAGATION / 2>/dev/null || true)"
case "$propagation" in
  *shared*) ;;
  *)
    echo "warning: mount propagation for $MOUNT_ROOT is '${propagation:-unknown}', expected 'shared'." >&2
    echo "         A recorder mounted after the container starts may be invisible to it." >&2
    echo "         Fix with: sudo mount --make-rshared /" >&2
    ;;
esac

render() {
  sed -e "s|@PROJECT_DIR@|$PROJECT_DIR|g" -e "s|@MOUNT@|$MOUNT|g" -e "s|@POLL_S@|$POLL_S|g" "$1"
}

echo "project: $PROJECT_DIR"
echo "mount:   $MOUNT (systemd-escaped: $(systemd-escape --path "$MOUNT"))"
echo "poll:    ${POLL_S}s"

run mkdir -p "$UNIT_DIR" "$PROJECT_DIR/logs/otel"
for unit in "$PATH_UNIT" "$SERVICE_UNIT"; do
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] would write $UNIT_DIR/$unit:"
    render "$SCRIPT_DIR/host/$unit" | sed 's/^/    /'
  else
    render "$SCRIPT_DIR/host/$unit" >"$UNIT_DIR/$unit"
  fi
done

run systemctl --user daemon-reload
run systemctl --user enable "$PATH_UNIT"
# restart, not `enable --now`: an already active .path unit keeps its old inotify watch after daemon-reload,
# so a re-install with a changed PathExists= would silently keep watching the previous path.
run systemctl --user restart "$PATH_UNIT"
echo "Installed. Status: systemctl --user status $PATH_UNIT"
