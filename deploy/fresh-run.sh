#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# The fresh-run (task 10.2, design row 63): the whole stack validated from scratch on its own throwaway Compose project,
# with the real Parakeet STT and the fake LLM. The CI `e2e` job and the local gate both run exactly this script.
#
#   deploy/fresh-run.sh                    build, start empty, backfill, transfer, wait, check, test-live, e2e, fresh specs, remove
#   FRESH_KEEP=1 deploy/fresh-run.sh       leave the stack up afterwards (with Jaeger) and print its addresses
#
# Env: FRESH_PROJECT (default voiceintake-fresh), FRESH_PORT_OFFSET (default 13000; uat/e2e +10000, smoke +11000, walk
# +12000; every port stays below the ephemeral range), PW_CHANNEL (Playwright browser; CI sets it empty).
# The real model is the one baked into the worker image the stack builds (target `worker`); there is no model cache to prepare.
# It never touches the live project `voiceintake`: make test-live and make e2e run only after the stack's own env is
# loaded and VI_LIVE_COMPOSE_PROJECT names this project (ui/playwright.fresh.config.ts, which decides and discards,
# refuses unless FRESH_STACK names a throwaway project). The exit status is that of the first failed check.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${FRESH_PROJECT:-voiceintake-fresh}"
OFFSET="${FRESH_PORT_OFFSET:-13000}"
case "$PROJECT" in
  voiceintake | voiceintake_*) echo "fresh-run: refusing project '$PROJECT': that name is the live stack" >&2; exit 2 ;;
esac
if ! [[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "fresh-run: project name must match [a-z0-9][a-z0-9_-]*, got '$PROJECT'" >&2
  exit 2
fi
if ! [[ "$OFFSET" =~ ^[0-9]+$ ]]; then
  echo "fresh-run: port offset must be a number, got '$OFFSET'" >&2
  exit 2
fi

STACK=(bash "$ROOT/deploy/throwaway-stack.sh" -p "$PROJECT" -o "$OFFSET")
STATE="$ROOT/.throwaway/$PROJECT"
WORK="$STATE/fresh"
DEVICE="$STATE/device/FAKEREC"
RAW="$STATE/data/raw-data"
OTEL="$STATE/data/logs/otel"
API="http://127.0.0.1:$((8000 + OFFSET))"
UI="http://127.0.0.1:$((8080 + OFFSET))"
JAEGER="http://127.0.0.1:$((16686 + OFFSET))"
AUDIO="$ROOT/tests/fixtures/audio"
FIXTURE="$AUDIO/01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3"
# Recorder-style names (YYMMDD_HHMM): the first committed note as recorded (backfilled, then a duplicate on the
# recorder), a distinct shorter note cut from it, and the two later real notes (tests/fixtures/README.md).
FULL_NAME="261107_1220.mp3"
CUT_NAME="261107_1300.mp3"
CUT_BYTES=1000000
SHORT1_SRC="$AUDIO/01a1fe8d-16a5-7527-ac2e-a8f81b19293e.mp3"
SHORT1_NAME="261120_1222.mp3"
SHORT2_SRC="$AUDIO/01a1feb1-3b60-74b8-91d5-c506b01f8737.mp3"
SHORT2_NAME="261120_1302.mp3"
RECORDINGS=4
KEEP="${FRESH_KEEP:-0}"

# The recordings are the owner's own notes and are not in the public snapshot: stop before anything is built.
for f in "$FIXTURE" "$SHORT1_SRC" "$SHORT2_SRC"; do
  [ -f "$f" ] || { echo "fresh-run: no recording ${f#"$ROOT"/} (the public copy does not include it)" >&2; exit 2; }
done

started=$SECONDS
step() { echo "== fresh-run: $*"; }
fail() {
  echo "fresh-run: FAIL: $*" >&2
  exit 1
}

# Removes $WORK only when it is inside .throwaway/ (the guard throwaway-stack.sh applies to its own state folder).
remove_work() {
  case "$WORK" in
    "$ROOT/.throwaway/"?*/fresh) rm -rf -- "$WORK" ;;
    *) echo "fresh-run: refusing to remove '$WORK'" >&2; exit 2 ;;
  esac
}

# shellcheck disable=SC2329 # run by the EXIT trap below
cleanup() {
  local status=$?
  if [ "$status" != 0 ] && [ -f "$STATE/stack.env" ]; then
    # `down` removes the state folder, so a failed run leaves its logs next to it (CI uploads this folder).
    local diag="$ROOT/.throwaway/fresh-diagnostics-$PROJECT"
    rm -rf -- "$diag"
    mkdir -p "$diag"
    "${STACK[@]}" compose logs --no-color >"$diag/compose.log" 2>&1 || true
    cp -r "$STATE/data/logs" "$diag/data-logs" 2>/dev/null || true
    echo "== fresh-run: diagnostics in $diag"
  fi
  if [ "$KEEP" = 1 ]; then
    echo "== fresh-run: stack left up (FRESH_KEEP=1)"
    echo "   UI      $UI"
    echo "   API     $API"
    echo "   Jaeger  $JAEGER"
    echo "== remove it with: bash deploy/throwaway-stack.sh -p $PROJECT -o $OFFSET down"
  else
    "${STACK[@]}" down >/dev/null 2>&1 || true
  fi
  echo "== fresh-run: exit $status after $((SECONDS - started)) s"
}

command -v docker >/dev/null || fail "docker is not on PATH"
command -v curl >/dev/null || fail "curl is not on PATH"
for f in "$FIXTURE" "$SHORT1_SRC" "$SHORT2_SRC"; do
  [ -f "$f" ] || fail "missing the committed recording $f"
done

# A leftover of an earlier crashed run would keep its data: start clean (this only addresses $PROJECT).
"${STACK[@]}" down >/dev/null 2>&1 || true
trap cleanup EXIT

# Prints the JSON value at the dotted PATH of the document on stdin (python3 is already needed by throwaway-stack.sh).
json() { python3 -c 'import json, sys
v = json.load(sys.stdin)
for k in sys.argv[1].split("."):
    v = v[int(k)] if isinstance(v, list) else v[k]
print(v)' "$1"; }

# The first `transfer ...:` line of a transfer's output must read `transfer <status>: ...`; echoes the value of KEY.
count() { sed -n "s/.*[ ]$2=\([0-9][0-9]*\).*/\1/p" <<<"$1" | head -n1; }

expect_counts() { # OUTPUT discovered copied duplicates
  local out="$1" got
  grep -q '^transfer succeeded:' <<<"$out" || fail "the transfer did not succeed: $out"
  for pair in "discovered=$2" "copied=$3" "duplicates=$4" "failed=0" "archive_failed=0"; do
    got="$(count "$out" "${pair%%=*}")"
    [ "$got" = "${pair#*=}" ] || fail "transfer ${pair%%=*}: expected ${pair#*=}, got '${got}' in: $out"
  done
}

step "starting from scratch (project $PROJECT, ports +$OFFSET): images, empty database, migrations, real STT, fake LLM"
remove_work 2>/dev/null || true
mkdir -p "$WORK/rec"
up_args=(--env LLM_PROVIDER=fake --env VI_ALLOW_FAKES=true)
# The worker runs with no outbound network (tasks 7.2; specs/transcription "No network for STT"): the override puts it
# on an internal network shared with postgres and the collector only. FRESH_ONLINE=1 skips it (and the egress check).
OFFLINE=1
[ "${FRESH_ONLINE:-0}" = 1 ] && OFFLINE=0
[ "$OFFLINE" = 1 ] && export VI_STACK_EXTRA_COMPOSE="$ROOT/deploy/compose.offline-worker.yaml"
[ "$KEEP" = 1 ] && up_args+=(--jaeger)
"${STACK[@]}" up "${up_args[@]}"

if [ "$OFFLINE" = 1 ]; then
  step "the worker has no egress: a request to huggingface.co must fail"
  if "${STACK[@]}" compose exec -T worker python -c 'import urllib.request
urllib.request.urlopen("https://huggingface.co", timeout=5)' >/dev/null 2>&1; then
    fail "the worker reached huggingface.co: it is not offline"
  fi
  echo "no egress from the worker (as required)"
fi

step "backfill the committed recording ($FULL_NAME)"
cp "$FIXTURE" "$RAW/$FULL_NAME"
out="$("${STACK[@]}" cli backfill /app/raw-data)"
echo "$out"
grep -qx 'backfill: registered=1 skipped=0 transcripts_imported=0' <<<"$out" || fail "unexpected backfill result: $out"
# Transcribed before the recorder shows up, as after a real backfill: the duplicate transfer below must then rewrite the
# transcript's empty device_path (task 10.12); make test-live compares the front matter with the API.
"${STACK[@]}" wait --timeout 900 --min-recordings 1

step "transfer from the fake recorder: the same recording (a duplicate), a cut of it and the two later notes"
cp "$FIXTURE" "$WORK/rec/$FULL_NAME"
head -c "$CUT_BYTES" "$FIXTURE" >"$WORK/rec/$CUT_NAME"
cp "$SHORT1_SRC" "$WORK/rec/$SHORT1_NAME"
cp "$SHORT2_SRC" "$WORK/rec/$SHORT2_NAME"
out="$("${STACK[@]}" seed "$WORK/rec/$FULL_NAME" "$WORK/rec/$CUT_NAME" "$WORK/rec/$SHORT1_NAME" "$WORK/rec/$SHORT2_NAME")"
echo "$out"
expect_counts "$out" 4 3 1

step "checking the duplicate: archived on the device, device_path filled in, not copied twice"
left="$(find "$DEVICE/REC_FILE" -type f | wc -l)"
[ "$left" = 0 ] || fail "$left file(s) left on the fake recorder after the transfer"
archived="$(find "$DEVICE/ARCHIVE" -type f | wc -l)"
[ "$archived" = 4 ] || fail "$archived file(s) in ARCHIVE/ on the fake recorder, expected 4"
recordings="$(curl -fsS "$API/api/recordings?limit=500")"
python3 - "$recordings" "$FULL_NAME" "$CUT_NAME" "$SHORT1_NAME" "$SHORT2_NAME" <<'PY' || fail "recordings after the transfer are not as expected"
import json, sys

rows = json.loads(sys.argv[1])["items"]
found = sorted((r["original_name"], r["origin"]) for r in rows)
want = sorted([(sys.argv[2], "backfill")] + [(name, "device") for name in sys.argv[3:]])
if found != want:
    sys.exit(f"recordings {found}, expected {want}")
back = next(r for r in rows if r["origin"] == "backfill")
if not back["device_path"] or not back["archive_path"]:
    sys.exit(f"backfilled recording: device_path={back['device_path']!r}, archive_path={back['archive_path']!r}")
PY

step "transcribe (real Parakeet) and tag (fake LLM): waiting for all $RECORDINGS recordings"
"${STACK[@]}" wait --timeout 900 --min-recordings "$RECORDINGS"

step "checking the model version and word timings of the done transcripts (counts only, no text)"
python3 - "$ROOT/deploy/model-pins.json" "$STATE/data/transcriptions" <<'PY' || fail "transcript model_version or words are not as expected"
import json, sys
from pathlib import Path

want = "rev:" + json.loads(Path(sys.argv[1]).read_text())["revision"][:16]
sidecars = sorted(Path(sys.argv[2]).glob("*.json"))
if not sidecars:
    sys.exit("no JSON sidecars")
segments = words = 0
for path in sidecars:
    doc = json.loads(path.read_text())
    if doc["model_version"] != want:
        sys.exit(f"{path.name}: model_version differs from {want}")
    for seg in doc["segments"]:
        segments += 1
        n = len(seg["text"].split())
        if len(seg["words"]) != n:
            sys.exit(f"{path.name}: a segment has {len(seg['words'])} words entries for {n} words")
        words += n
print(f"{len(sidecars)} sidecars at {want}; {segments} segments, {words} words, one entry per word")
PY

step "checking the backfilled recording's transcript front matter carries the device_path the duplicate filled in"
python3 - "$(curl -fsS "$API/api/recordings?limit=500")" "$STATE/data/transcriptions" <<'PY' || fail "front matter device_path is stale"
import json, sys
from pathlib import Path

back = next(r for r in json.loads(sys.argv[1])["items"] if r["origin"] == "backfill")
lines = (Path(sys.argv[2]) / f"{back['id']}.md").read_text().split("\n")
front = next((line for line in lines[1 : lines.index("---", 1)] if line.startswith("device_path:")), "")
if json.loads(front.partition(":")[2].strip() or "null") != back["device_path"]:
    sys.exit("the transcript's device_path differs from the database")  # no value printed: names only
PY

step "the transfer run's trace is in logs/otel/traces.jsonl"
trace_id="$(curl -fsS "$API/api/transfers?limit=5" | python3 -c '
import json, sys
runs = json.load(sys.stdin)["items"]
runs = [r for r in runs if r["discovered"] == 4]
if len(runs) != 1 or not runs[0]["trace_id"]:
    sys.exit(f"expected one transfer run of 4 files with a trace id, got {len(runs)}")
print(runs[0]["trace_id"])')" || fail "no trace id for the transfer run"
deadline=$((SECONDS + 120))
until grep -qs "$trace_id" "$OTEL"/traces*.jsonl; do
  [ "$SECONDS" -lt "$deadline" ] || fail "trace $trace_id is not in $OTEL after 120 s"
  sleep 2
done
echo "trace $trace_id found"

step "transfer again from the archived recorder: nothing to copy"
out="$("${STACK[@]}" transfer)"
echo "$out"
expect_counts "$out" 0 0 0

step "live suite and Playwright against $PROJECT"
eval "$("${STACK[@]}" env)"
[ "${VI_LIVE_COMPOSE_PROJECT:-}" = "$PROJECT" ] || fail "VI_LIVE_COMPOSE_PROJECT is '${VI_LIVE_COMPOSE_PROJECT:-}', not $PROJECT: refusing to test"
(cd "$ROOT" && make test-live) || fail "make test-live failed"
(cd "$ROOT" && make e2e) || fail "make e2e failed"
# The real-speech specs decide, change and discard, so they run last (task 10.11); the config refuses without FRESH_STACK.
(cd "$ROOT/ui" && FRESH_STACK="$PROJECT" npm run --silent test:fresh) || fail "the real-speech Playwright specs failed"
step "passed"
