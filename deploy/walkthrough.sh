#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# The UAT walkthrough (task 10.6): Playwright specs that do what the human UAT of M1 to M3 does (decide, flag, edit,
# re-tag, bulk accept, discard and un-discard, a worker banner and a re-transcription after a model switch) against a
# throwaway Compose project with the fake STT engine and the fake LLM, seeded with the synthetic notes in tests/fixtures/walkthrough/. It never touches the live project `voiceintake`.
#
#   deploy/walkthrough.sh                    build, start, seed, run the specs, remove the stack
#   WALKTHROUGH_KEEP=1 deploy/walkthrough.sh leave the stack up afterwards and print its URL (for your own UAT)
#
# Env: WALKTHROUGH_PROJECT (default voiceintake-walk), WALKTHROUGH_PORT_OFFSET (default 12000; the e2e stack uses 10000).
# The exit status is Playwright's.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${WALKTHROUGH_PROJECT:-voiceintake-walk}"
OFFSET="${WALKTHROUGH_PORT_OFFSET:-12000}"
STACK=(bash "$ROOT/deploy/throwaway-stack.sh" -p "$PROJECT" -o "$OFFSET")
# Inside the stack's state folder, so a kept stack keeps its FAKE_FIXTURES mount and `throwaway-stack.sh down` removes it.
WORK="$ROOT/.throwaway/$PROJECT/walkthrough"
# stack.sh refuses `voiceintake` itself; refuse early so nothing is built or written for it.
case "$PROJECT" in
  voiceintake | voiceintake_*) echo "walkthrough: refusing project '$PROJECT': that name is the live stack" >&2; exit 2 ;;
esac
# Same name rule as throwaway-stack.sh, checked before any path is built into an `rm -rf`.
if ! [[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "walkthrough: project name must match [a-z0-9][a-z0-9_-]*, got '$PROJECT'" >&2
  exit 2
fi

# Removes $WORK only when it is inside .throwaway/ (the guard throwaway-stack.sh applies to its own state folder).
remove_work() {
  case "$WORK" in
    "$ROOT/.throwaway/"?*) rm -rf -- "$WORK" ;;
    *) echo "walkthrough: refusing to remove '$WORK'" >&2; exit 2 ;;
  esac
}

started=$SECONDS
# shellcheck disable=SC2329 # run by the EXIT trap below
cleanup() {
  if [ "${WALKTHROUGH_KEEP:-0}" = 1 ]; then
    echo "== walkthrough: stack left up (WALKTHROUGH_KEEP=1)"
    "${STACK[@]}" env | grep -E 'E2E_BASE_URL|VI_LIVE_API' || true
    echo "== remove it with: deploy/throwaway-stack.sh -p $PROJECT -o $OFFSET down"
  else
    "${STACK[@]}" down || true
    remove_work
  fi
}

# A leftover stack of an earlier crashed run would keep its data: start clean (this only addresses $PROJECT).
"${STACK[@]}" down >/dev/null 2>&1 || true
trap cleanup EXIT

echo "== walkthrough: building the synthetic notes"
remove_work
mkdir -p "$WORK"
if command -v uv >/dev/null 2>&1; then
  uv run python "$ROOT/tests/fixtures/walkthrough/build.py" "$WORK"
else
  python3 "$ROOT/tests/fixtures/walkthrough/build.py" "$WORK"
fi
notes="$(grep -c '"file":' "$ROOT/tests/fixtures/walkthrough/notes.json")"

"${STACK[@]}" up \
  --fixtures "$WORK/fixtures" \
  --env STT_ENGINE=fake --env LLM_PROVIDER=fake --env VI_ALLOW_FAKES=true \
  --env FAKE_FIXTURES=/app/fixtures/fixtures.json
"${STACK[@]}" seed --tree "$WORK/device"
"${STACK[@]}" wait --timeout 300 --min-recordings "$notes"

eval "$("${STACK[@]}" env)"
# The specs press decision keys, so the config refuses to run unless this names a throwaway project.
export WALKTHROUGH_STACK="$PROJECT"
# For the re-transcription spec: where the generated fixtures file (it rewrites it to switch the fake model's identity)
# and the notes it seeds itself (device-retranscribe/) are.
export WALKTHROUGH_WORK="$WORK"
status=0
(cd "$ROOT/ui" && npm run --silent test:walkthrough) || status=$?
echo "== walkthrough: Playwright exit $status after $((SECONDS - started)) s"
exit "$status"
