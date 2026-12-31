#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# The comparison smoke run (task 3.7, design D13): one real candidate model on the three committed fixture recordings,
# on its own throwaway Compose project. Manual; not part of `make check` or CI.
#
#   deploy/compare-smoke.sh                       build, start, transcribe with the real Parakeet, sample, fetch, run, check, remove
#   COMPARE_SMOKE_KEEP=1 deploy/compare-smoke.sh  leave the stack up afterwards
#
# Env: COMPARE_SMOKE_PROJECT (default voiceintake-csmoke), COMPARE_SMOKE_PORT_OFFSET (default 14000; uat/e2e +10000,
# smoke +11000, walk +12000, fresh +13000), VI_STT_CACHE (production model cache, as for throwaway-stack.sh),
# VI_COMPARE_STT_CACHE (compare model cache; warm it and the ~2.5 GB download is skipped), COMPARE_SEED (a host folder with
# earlier downloads, mounted read-only at /seed for `fetch-models --seed-from`), COMPARE_SMOKE_TIMEOUT (seconds to wait for the
# transcripts, default 900).
# The fixtures hold personal content: this script prints counts, lengths and timestamps only, never words, and writes
# outside tests/fixtures/. It never touches the live project `voiceintake` or its comparisons/, raw-data/ or pgdata.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${COMPARE_SMOKE_PROJECT:-voiceintake-csmoke}"
OFFSET="${COMPARE_SMOKE_PORT_OFFSET:-14000}"
MODEL="parakeet-tdt-0.6b-v3-fp32"
KEEP="${COMPARE_SMOKE_KEEP:-0}"
SEED="${COMPARE_SEED:-}"
TIMEOUT="${COMPARE_SMOKE_TIMEOUT:-900}"
case "$PROJECT" in
  voiceintake | voiceintake_*) echo "compare-smoke: refusing project '$PROJECT': that name is the live stack" >&2; exit 2 ;;
esac
if ! [[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "compare-smoke: project name must match [a-z0-9][a-z0-9_-]*, got '$PROJECT'" >&2
  exit 2
fi
if ! [[ "$OFFSET" =~ ^[0-9]+$ ]]; then
  echo "compare-smoke: port offset must be a number, got '$OFFSET'" >&2
  exit 2
fi
if ! [[ "$TIMEOUT" =~ ^[0-9]+$ ]]; then
  echo "compare-smoke: COMPARE_SMOKE_TIMEOUT must be a number of seconds, got '$TIMEOUT'" >&2
  exit 2
fi
if [ -n "$SEED" ] && [ ! -d "$SEED" ]; then
  echo "compare-smoke: COMPARE_SEED '$SEED' is not a directory" >&2
  exit 2
fi

STACK=(bash "$ROOT/deploy/throwaway-stack.sh" -p "$PROJECT" -o "$OFFSET")
STATE="$ROOT/.throwaway/$PROJECT"
WORK="$STATE/compare-smoke"
COMPARISONS="$STATE/data/comparisons"
TRANSCRIPTS="$STATE/data/transcriptions"
AUDIO="$ROOT/tests/fixtures/audio"
# Recorder-style names for the three committed recordings (tests/fixtures/README.md).
NAMES=(261107_1220.mp3 261120_1222.mp3 261120_1302.mp3)
SOURCES=(
  "$AUDIO/01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3"
  "$AUDIO/01a1fe8d-16a5-7527-ac2e-a8f81b19293e.mp3"
  "$AUDIO/01a1feb1-3b60-74b8-91d5-c506b01f8737.mp3"
)

# The recordings are the owner's own notes and are not in the public snapshot: stop before anything is built.
for f in "${SOURCES[@]}"; do
  [ -f "$f" ] || { echo "compare-smoke: no recording ${f#"$ROOT"/} (the public copy does not include it)" >&2; exit 2; }
done

started=$SECONDS
step() { echo "== compare-smoke: $*"; }
fail() {
  echo "compare-smoke: FAIL: $*" >&2
  exit 1
}

# shellcheck disable=SC2329 # run by the EXIT trap below
cleanup() {
  local status=$?
  if [ "$status" != 0 ] && [ -f "$STATE/stack.env" ]; then
    # `down` removes the state folder, so a failed run leaves its logs (no transcript text is logged) next to it.
    local diag="$ROOT/.throwaway/compare-smoke-diagnostics-$PROJECT"
    rm -rf -- "$diag"
    mkdir -p "$diag"
    "${STACK[@]}" compose --profile compare logs --no-color >"$diag/compose.log" 2>&1 || true
    [ -d "$COMPARISONS" ] && cp "$COMPARISONS"/*/run.json "$diag/" 2>/dev/null || true
    echo "== compare-smoke: diagnostics in $diag"
  fi
  if [ "$KEEP" = 1 ]; then
    echo "== compare-smoke: stack left up (COMPARE_SMOKE_KEEP=1)"
    echo "== remove it with: bash deploy/throwaway-stack.sh -p $PROJECT -o $OFFSET down"
  else
    "${STACK[@]}" down >/dev/null 2>&1 || true
  fi
  echo "== compare-smoke: exit $status after $((SECONDS - started)) s"
}

command -v docker >/dev/null || fail "docker is not on PATH"
command -v python3 >/dev/null || fail "python3 is not on PATH"
for f in "${SOURCES[@]}"; do
  [ -f "$f" ] || fail "missing the committed recording $f"
done

# A leftover of an earlier crashed run would keep its data: start clean (this only addresses $PROJECT).
"${STACK[@]}" down >/dev/null 2>&1 || true
trap cleanup EXIT

VI_GIT_COMMIT="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
export VI_GIT_COMMIT

step "starting from scratch (project $PROJECT, ports +$OFFSET): real STT, fake LLM"
"${STACK[@]}" up --env LLM_PROVIDER=fake --env VI_ALLOW_FAKES=true

step "transfer the three committed recordings from the fake recorder"
mkdir -p "$WORK/rec"
files=()
for i in "${!NAMES[@]}"; do
  cp "${SOURCES[$i]}" "$WORK/rec/${NAMES[$i]}"
  files+=("$WORK/rec/${NAMES[$i]}")
done
out="$("${STACK[@]}" seed "${files[@]}")"
grep -q '^transfer succeeded:' <<<"$out" || fail "the transfer did not succeed (see the transfer counts: $(grep -o '[a-z_]*=[0-9]*' <<<"$out" | tr '\n' ' '))"
echo "transfer succeeded"

step "waiting for the three transcripts (real Parakeet, timeout $TIMEOUT s)"
"${STACK[@]}" wait --timeout "$TIMEOUT" --min-recordings 3

step "vi compare sample"
out="$("${STACK[@]}" cli compare sample)"
run_id="$(sed -n 's/^run id: \([0-9a-f-]\{36\}\)$/\1/p' <<<"$out" | head -n1)"
[[ "$run_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || fail "no run id in the output of 'vi compare sample'"
[ -f "$COMPARISONS/$run_id/sample.json" ] || fail "sample.json is missing for run $run_id"
echo "run $run_id sampled"

step "vi compare fetch-models --models $MODEL (network; the compare cache is kept between runs)"
fetch=(--profile compare run --rm -T -e HF_HUB_OFFLINE=0)
[ -n "$SEED" ] && fetch+=(-v "$(realpath "$SEED"):/seed:ro")
fetch+=(compare vi compare fetch-models --models "$MODEL")
[ -n "$SEED" ] && fetch+=(--seed-from /seed)
"${STACK[@]}" compose "${fetch[@]}" || fail "fetch-models failed"

step "vi compare run $run_id --models $MODEL (offline)"
"${STACK[@]}" compose --profile compare run --rm -T -e HF_HUB_OFFLINE=1 compare vi compare run "$run_id" --models "$MODEL" ||
  fail "vi compare run failed"

step "checks (counts only)"
python3 - "$COMPARISONS/$run_id" "$MODEL" "$TRANSCRIPTS" <<'PY' || fail "the run's results are not as expected"
import json
import sys
from pathlib import Path

run_dir, model, transcripts = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
MIN_TEXT = 12  # shorter baseline texts could occur in run.json by chance (a code, a name)
problems: list[str] = []
raw = (run_dir / "run.json").read_text(encoding="utf-8")
manifest = json.loads(raw)
recordings = manifest["recordings"]
if len(recordings) != 3:
    problems.append(f"{len(recordings)} recordings in run.json, expected 3")
pairs = manifest["pairs"].get(model, {})
done = sum(1 for p in pairs.values() if p.get("status") == "done")
if len(pairs) != 3 or done != 3:
    problems.append(f"pairs done {done} of {len(pairs)}, expected 3 of 3")
others = [d.name for d in (run_dir / "hyp").iterdir() if d.is_dir() and d.name != model]
if len(others) != 1:
    problems.append(f"{len(others)} baseline folders under hyp/, expected 1")
base_key = others[0] if others else ""
same = vad_ok = leaked = segments = 0
for rec in recordings:
    rid = rec["recording_id"]
    try:
        cand = json.loads((run_dir / "hyp" / model / f"{rid}.json").read_text(encoding="utf-8"))["segments"]
        base = json.loads((run_dir / "hyp" / base_key / f"{rid}.json").read_text(encoding="utf-8"))["segments"]
    except (OSError, KeyError, ValueError) as exc:
        problems.append(f"a hyp file is unreadable ({type(exc).__name__})")
        continue
    segments += len(cand)
    if len(cand) == len(base) and all(
        (c["start"], c["end"]) == (b["start"], b["end"]) for c, b in zip(cand, base, strict=True)
    ):
        same += 1
    else:
        problems.append(f"a recording has {len(cand)} candidate and {len(base)} baseline segments, or differing bounds")
    vad = rec.get("vad") or {}
    if all(type(vad.get(k)) is int for k in ("dropped_chunks", "unmatched_segments")):
        vad_ok += 1
    else:
        problems.append("a recording's VAD counts are not integers")
    texts = [s["text"] for s in base if len(s.get("text", "")) >= MIN_TEXT]
    leaked += sum(1 for t in texts if t in raw) + sum(1 for s in cand if len(s.get("text", "")) >= MIN_TEXT and s["text"] in raw)
print(f"recordings {len(recordings)}, pairs done {done}/{len(pairs)}, segments {segments}, bounds identical {same}/3, VAD integer {vad_ok}/3, texts in run.json {leaked}")
if leaked:
    problems.append(f"{leaked} segment text(s) found in run.json")
if problems:
    print("compare-smoke: FAIL: " + "; ".join(problems), file=sys.stderr)
    sys.exit(1)
print("PASS")
PY
step "passed"
