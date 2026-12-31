#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Last lines of one service's log, no colour.
#   logs.sh SERVICE [N]      N defaults to 100
# SERVICE is a compose service: postgres, migrate, api, worker, ui, otel-collector, jaeger or cli.
set -euo pipefail

usage() { sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//'; }

case "${1:-}" in
  -h | --help) usage; exit 0 ;;
  "") usage >&2; exit 2 ;;
esac
service="$1"
lines="${2:-100}"
[[ "$service" =~ ^[a-z0-9-]+$ ]] || { echo "logs: bad service name" >&2; exit 2; }
[[ "$lines" =~ ^[0-9]+$ ]] || { echo "logs: N must be a number" >&2; exit 2; }

# shellcheck source=lib.sh disable=SC1091
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

dc logs --no-color --tail="$lines" "$service"
