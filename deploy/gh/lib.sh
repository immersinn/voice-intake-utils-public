# SPDX-License-Identifier: AGPL-3.0-or-later
# shellcheck shell=bash
# shellcheck disable=SC2034  # PRJ and COPILOT_REVIEWER are read by the scripts that source this file
# Shared helpers for deploy/gh/*.sh. Sourced, not executed. Needs gh (authenticated) and jq only.
# Read helpers (GET calls and GraphQL queries) live here; the scripts that write to GitHub are pr-copilot.sh, pr-ci.sh and pr-reply.sh.

# Logins GitHub uses for Copilot: REST reviews say "copilot-pull-request-reviewer[bot]", GraphQL authors drop the "[bot]",
# and the timeline's requested_reviewer says "Copilot".
COPILOT_LOGIN_RE='^(Copilot|copilot-pull-request-reviewer(\[bot\])?)$'
COPILOT_REVIEWER='copilot-pull-request-reviewer[bot]'

die() {
  echo "error: $*" >&2
  exit 2
}

# gh_get WHAT CMD [ARG...]: runs CMD (a gh command) and prints its stdout; the read helper for every gh lookup (round 5 F8).
# A failed call is tried up to 3 times, waiting between tries as GH_RETRY_DELAYS says (seconds, default "2 5"; tests set "0 0"),
# because GitHub fails a call now and then and the next one works. After the last failure it prints one line
# `error: WHAT: <first line of gh's stderr> (after N tries)` to stderr and returns 2, never 0 and never silently.
# Two per-call switches, set as a prefix (`GH_QUIET=1 gh_get ...`), for reads that have a fallback by design:
#   GH_STOP_RE=REGEX  a failure whose stderr matches is an answer, not a glitch: no retry, no message, return 3
#   GH_QUIET=1        no error line after the last failure (the caller falls back and says so itself)
# stderr is held in a variable, not a temp file, so an interrupted long watch leaves nothing behind.
gh_get() {
  local what=$1 delays out err rc try=1
  shift
  read -ra delays <<<"${GH_RETRY_DELAYS:-2 5}"
  while true; do
    eval "$({ err=$({ out=$("$@"); rc=$?; declare -p out rc >&3; } 2>&1); declare -p err; } 3>&1)"
    if [ "$rc" -eq 0 ]; then
      printf '%s\n' "$out"
      return 0
    fi
    if [ -n "${GH_STOP_RE:-}" ] && [[ $err =~ $GH_STOP_RE ]]; then
      return 3
    fi
    [ "$try" -le "${#delays[@]}" ] || break
    sleep "${delays[$((try - 1))]}"
    try=$((try + 1))
  done
  [ -n "${GH_QUIET:-}" ] || echo "error: $what: $(head -n 1 <<<"${err:-gh failed without a message}") (after $try tries)" >&2
  return 2
}

# usage SCRIPT: print the leading comment block of SCRIPT (the usage header)
usage() {
  sed -n '2,/^[^#]/{/^#/s/^# \{0,1\}//p}' "$1"
}

# gh_init: sets REPO, OWNER and NAME from the current checkout
gh_init() {
  command -v gh >/dev/null 2>&1 || die "gh CLI not found; install it from https://cli.github.com/"
  command -v jq >/dev/null 2>&1 || die "jq not found"
  REPO=$(gh_get "resolving the repository" gh repo view --json nameWithOwner -q .nameWithOwner) ||
    die "cannot resolve the repository; run from the checkout with gh authenticated"
  OWNER=${REPO%%/*}
  NAME=${REPO##*/}
}

# need_pr_number VALUE: die unless VALUE is all digits. Every script calls it on its PR argument while parsing arguments (before
# any gh call), so a value such as '9;gh pr merge 9' is refused whatever path it took to get here (a shell, make, an agent).
need_pr_number() {
  [[ $1 =~ ^[0-9]+$ ]] || die "PR must be a number (digits only), got '$1'"
}

# resolve_pr [N]: sets PR to N, else to the pull request of the current branch (empty when there is none)
resolve_pr() {
  PR=""
  if [ -n "${1:-}" ]; then
    need_pr_number "$1"
    PR=$1
  else
    # Round 5 F8: only "no pull request for this branch" means none; any other failure (after the retries) stops with its message
    # instead of reading as "pr: none".
    local rc=0
    PR=$(GH_STOP_RE='no pull requests found' gh_get "looking up the pull request of the current branch" gh pr view --json number -q .number) || rc=$?
    case $rc in
      0) ;;
      3) PR="" ;;
      *) return 2 ;;
    esac
  fi
}

require_pr() {
  [ -n "${PR:-}" ] || die "no pull request for the current branch; pass a PR number"
}

# fetch_pr: sets PRJ to the PR's JSON (state, head, base, check rollup with the dispatched checks merged in) and PRJ_OWN to the
# same without them (the PR's own pull_request runs). Returns 1 on any failed or empty lookup; every step checks its own status,
# because callers run it inside `if !`, where errexit is off (PR 27 review).
fetch_pr() {
  PRJ=$(gh_get "reading PR $PR" gh pr view "$PR" --json number,url,state,isDraft,baseRefName,headRefName,headRefOid,statusCheckRollup) ||
    return 1
  [ -n "$PRJ" ] || {
    echo "error: reading PR $PR: gh printed nothing" >&2
    return 1
  }
  PRJ_OWN=$PRJ
  # Manual runs (deploy/gh/pr-ci.sh: a draft's hand-off, or --full on a ready PR; tiered CI, user 2026-11-26) attach their
  # checks to the commit, not to the PR's check rollup, so add them here, for drafts and ready PRs alike (PR 27 review);
  # checks_of then lets the newer run outrank the older one of the same workflow and name.
  local extra sha
  sha=$(jq -r .headRefOid <<<"$PRJ") || return 1
  extra=$(dispatched_checks "$sha") || return 1
  PRJ=$(jq --slurpfile xs <(printf '%s' "$extra") '.statusCheckRollup = ((.statusCheckRollup // []) + $xs[0])' <<<"$PRJ") || {
    echo "error: merging the dispatched checks into the PR's checks: jq failed (message above)" >&2
    return 1
  }
}

# ci_unchecked: succeeds when CI has not run on the head (no_ci_result). A draft counts its dispatched runs (PRJ); a ready PR
# counts only its own pull_request runs (PRJ_OWN), so a light dispatch from its draft days cannot stand in for the run that
# marking it ready starts, before that run registers (PR 27 review: a PR into main would read green without its heavy tier).
ci_unchecked() {
  if [ "$(jq -r .isDraft <<<"$PRJ")" = "true" ]; then
    no_ci_result "$(checks_of "$PRJ")"
  else
    no_ci_result "$(checks_of "$PRJ_OWN")"
  fi
}

# dispatched_checks SHA: the check runs of SHA's workflow_dispatch runs of ci and security (the workflows pr-ci.sh starts; other
# manual workflows such as stt-real are not CI evidence), in the shape of the PR check rollup (workflowName from the run). Every
# such run that is not finished adds one pending placeholder until it is, so a watcher never reads older checks as final while
# later jobs of the run have not registered yet (PR 27 review). Only the latest dispatch per workflow can add a placeholder; one
# that finished without any job (cancelled while queued) adds a finished placeholder with its conclusion, so it fails instead of
# letting older checks stand. A failed lookup or an unexpected answer returns 1: the caller retries or stops, never falls back
# to the PR's own checks alone.
dispatched_checks() {
  local runs checks
  runs=$(gh_get "reading the dispatched runs of ${1:0:7}" gh api "repos/$REPO/actions/runs?head_sha=$1&event=workflow_dispatch&per_page=50") || return 1
  checks=$(gh_get "reading the check runs of ${1:0:7}" gh api "repos/$REPO/commits/$1/check-runs?per_page=100") || return 1
  # The JSON goes in through files, not arguments: one argument may not exceed 128 KiB on Linux, and a head with a few dozen
  # check runs is larger ("Argument list too long", which 2>/dev/null used to hide; round 5 F8).
  jq -cen --slurpfile rs <(printf '%s' "$runs") --slurpfile cs <(printf '%s' "$checks") '
      $rs[0] as $r | $cs[0] as $c
      | ($r.workflow_runs | map(select(.name | IN("ci", "security")))) as $all
      | ($all | group_by(.name) | map(max_by(.created_at // ""))) as $runs
      | ([ $c.check_runs[] | .check_suite.id | tostring ] | unique) as $with
      | ($all | map({key: (.check_suite_id | tostring), value: .name}) | from_entries) as $wf
      | [ $c.check_runs[] | select($wf[(.check_suite.id | tostring)] != null)
          | { __typename: "CheckRun", name, workflowName: $wf[(.check_suite.id | tostring)],
              status: (.status | ascii_upcase), conclusion: ((.conclusion // "") | ascii_upcase),
              startedAt: (.started_at // ""), detailsUrl: (.details_url // .html_url // "") } ]
        + [ $runs[] | select(.status != "completed")
            | { __typename: "CheckRun", name: "(\(.name) run \(.status))", workflowName: .name, status: "QUEUED",
                conclusion: "", startedAt: "", detailsUrl: (.html_url // "") } ]
        + [ $runs[] | select(.status == "completed" and ((.check_suite_id | tostring) | IN($with[]) | not))
            | { __typename: "CheckRun", name: "(\(.name) run \(.conclusion // "ended"))", workflowName: .name,
                status: "COMPLETED", conclusion: ((.conclusion // "failure") | ascii_upcase), startedAt: (.created_at // ""),
                detailsUrl: (.html_url // "") } ]' || {
    echo "error: combining the dispatched checks of ${1:0:7}: jq failed (message above)" >&2
    return 1
  }
}

# checks_of PRJ: JSON array [{name, wf, url, raw, bucket}] for the head commit; bucket is pass | fail | pending.
# SUCCESS, SKIPPED and NEUTRAL count as pass. A re-run of the same check replaces the earlier run: a run that has not completed
# (queued or in progress, so no start time yet) outranks any finished run, then the latest start, then the highest job id.
checks_of() {
  jq '
    [ (.statusCheckRollup // [])[]
      | { name: (.name // .context),
          wf: (.workflowName // ""),
          started: (.startedAt // ""),
          url: (.detailsUrl // .targetUrl // ""),
          id: (((.detailsUrl // .targetUrl // "") | [scan("/(?:job|runs)/([0-9]+)")] | last // ["0"]) | .[0] | tonumber),
          raw: (if .__typename == "StatusContext" then .state
                else ((.status // "") + (if (.conclusion // "") != "" then "/" + .conclusion else "" end)) end),
          bucket: (if .__typename == "StatusContext" then
                     (if .state == "SUCCESS" then "pass"
                      elif (.state == "PENDING" or .state == "EXPECTED") then "pending" else "fail" end)
                   elif (.status // "") != "COMPLETED" then "pending"
                   elif ((.conclusion // "") | IN("SUCCESS", "SKIPPED", "NEUTRAL")) then "pass"
                   else "fail" end) } ]
    | group_by(.wf + "/" + .name)
    | map(max_by([(if .bucket == "pending" then 1 else 0 end), .started, .id]) | del(.id))
    | sort_by(.name)' <<<"$1"
}

# check_counts CHECKS: prints "PASS FAIL PENDING"
check_counts() {
  jq -r '[(map(select(.bucket == "pass")) | length), (map(select(.bucket == "fail")) | length),
          (map(select(.bucket == "pending")) | length)] | join(" ")' <<<"$1"
}

# no_ci_result CHECKS: succeeds when no check on the head actually ran, or when the ci or the security workflow is there with
# only SKIPPED checks (a workflow that has not registered yet is the required-checks wait's business). Every real run of either workflow runs at least one job in every tier (workflows-lint
# and changes; secrets, semgrep and trivy-fs), so this means CI has not run on the head: a draft (it skips every job; dispatch
# with pr-ci.sh), or a PR just marked ready whose runs have not registered yet. Skipped heavy jobs next to real light results are
# the normal spec-branch tier and do not match (PR 27 review: one optional manual workflow is no evidence for ci and security).
no_ci_result() {
  jq -e '. as $c
    | (length > 0 and all(.raw == "COMPLETED/SKIPPED"))
      or any("ci", "security"; . as $w | ([ $c[] | select(.wf == $w) ] | length > 0 and all(.raw == "COMPLETED/SKIPPED")))
    ' <<<"$1" >/dev/null
}

# names_of CHECKS BUCKET: comma-separated check names in that bucket
names_of() {
  jq -r --arg b "$2" '[.[] | select(.bucket == $b) | .name] | join(", ")' <<<"$1"
}

# required_load BASE: sets REQUIRED (JSON array of the check names the base branch requires) and REQUIRED_SOURCE (protection |
# protect-main.sh | none). GitHub registers the checks of each workflow at its own time, so "no check is pending" on the head
# does not mean every check has arrived; the required set says what must be there. Source order: the branch protection API
# (needs admin rights; .contexts and .checks[].context), else the contexts list in deploy/github/protect-main.sh, else none (the
# caller falls back to the checks it sees, and a warning says the set may be partial). Cached per base, so call it directly,
# not inside $(...), or the cache is lost with the subshell. Always returns 0.
required_load() {
  local base=$1 enc out file
  [ "${REQUIRED_BASE:-}" != "$base" ] || return 0
  REQUIRED_BASE=$base
  REQUIRED='[]'
  REQUIRED_SOURCE=none
  enc=$(jq -rn --arg b "$base" '$b | @uri' | sed 's|%2F|/|g')
  # 403 and 404 are the normal answer without admin rights: no retry; other failures are retried, then fall back (round 5 F8)
  if out=$(GH_QUIET=1 GH_STOP_RE='HTTP 40[34]' gh_get "reading the required checks of $base" gh api "repos/$REPO/branches/$enc/protection/required_status_checks" \
    --jq '[(.contexts // [])[], ((.checks // [])[] | .context)] | unique') &&
    jq -e 'length > 0' <<<"$out" >/dev/null 2>&1; then
    REQUIRED=$out
    REQUIRED_SOURCE=protection
  else
    file="$(dirname "${BASH_SOURCE[0]}")/../github/protect-main.sh"
    # the first quoted string is the "contexts" key itself, the rest are the names
    out=$({ [ ! -r "$file" ] || tr '\n' ' ' <"$file" | grep -o '"contexts"[[:space:]]*:[[:space:]]*\[[^]]*\]' |
      grep -o '"[^"]*"' | tail -n +2 | jq -s .; } 2>/dev/null) || out='[]'
    if [ -n "$out" ] && jq -e 'length > 0' <<<"$out" >/dev/null 2>&1; then
      REQUIRED=$out
      REQUIRED_SOURCE=protect-main.sh
    fi
  fi
  case $REQUIRED_SOURCE in
    protection) echo "required checks for $base: $(jq length <<<"$REQUIRED") (branch protection)" >&2 ;;
    protect-main.sh) echo "required checks for $base: $(jq length <<<"$REQUIRED") (deploy/github/protect-main.sh; branch protection not readable)" >&2 ;;
    *) echo "warning: required checks for $base unknown (branch protection not readable, no list in deploy/github/protect-main.sh); the set of checks may be partial" >&2 ;;
  esac
}

# required_counts CHECKS: prints "PRESENT TOTAL": how many required checks have reported on the head (in any state)
required_counts() {
  jq -r --argjson req "$REQUIRED" '. as $c | [$req[] | select(. as $n | $c | any(.name == $n))] | "\(length) \($req | length)"' <<<"$1"
}

# required_missing CHECKS: comma-separated required check names that have not reported on the head yet
required_missing() {
  jq -r --argjson req "$REQUIRED" '. as $c | [$req[] | select(. as $n | $c | any(.name == $n) | not)] | join(", ")' <<<"$1"
}

# timeline_json: the issue timeline of PR as one JSON array
timeline_json() {
  local out
  out=$(gh_get "reading the timeline of PR $PR" gh api --paginate "repos/$REPO/issues/$PR/timeline") || return 2
  jq -s 'add // []' <<<"$out"
}

# copilot_event TIMELINE KIND: created_at of the latest Copilot "request" (review_requested for Copilot) or "work"
# (copilot_work_started) event; empty when there is none. Timestamps are ISO 8601 UTC, so they compare as strings.
copilot_event() {
  jq -r --arg re "$COPILOT_LOGIN_RE" --arg kind "$2" '
    [ .[] | select(
        ($kind == "request" and .event == "review_requested" and ((.requested_reviewer.login // "") | test($re)))
        or ($kind == "work" and .event == "copilot_work_started")) | .created_at ]
    | max // ""' <<<"$1"
}

# copilot_reviews_json: all Copilot reviews of PR, oldest first
copilot_reviews_json() {
  local out
  out=$(gh_get "reading the reviews of PR $PR" gh api --paginate "repos/$REPO/pulls/$PR/reviews") || return 2
  jq -s --arg re "$COPILOT_LOGIN_RE" \
      'add // [] | map(select((.user.login // "") | test($re)) | select(.submitted_at != null)) | sort_by(.submitted_at)' <<<"$out"
}

# threads_json: every review thread of PR as one JSON array (first comment only, plus the comment count)
threads_json() {
  local out
  # shellcheck disable=SC2016  # $owner, $name, $pr and $endCursor are GraphQL variables, not shell
  out=$(gh_get "reading the review threads of PR $PR" gh api graphql --paginate -f owner="$OWNER" -f name="$NAME" -F pr="$PR" -f query='
    query($owner: String!, $name: String!, $pr: Int!, $endCursor: String) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $pr) {
          reviewThreads(first: 100, after: $endCursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id isResolved isOutdated
              comments(first: 1) { totalCount nodes { databaseId path line originalLine body author { login } pullRequestReview { databaseId } } }
            }
          }
        }
      }
    }') || return 2
  jq -s '[.[].data.repository.pullRequest.reviewThreads.nodes[]]' <<<"$out"
}

# remote_sha BRANCH: SHA of the branch on GitHub; empty output when it is not pushed (404); status 1 on other errors.
# Uses the API instead of git ls-remote, so no git credentials are involved.
remote_sha() {
  local out rc=0
  # Not Found is the answer for an unpushed branch, not a glitch; every other failure is retried (Copilot on PR 29)
  out=$(GH_STOP_RE='Not Found|404' gh_get "reading remote branch $1" gh api "repos/$REPO/git/ref/heads/$1" --jq .object.sha) ||
    rc=$?
  case $rc in
    0) printf '%s' "$out" ;;
    3) return 0 ;;
    *) return 1 ;;
  esac
}

# sync_state LOCAL_SHA REMOTE_SHA: in-sync | not-pushed | ahead N | behind N | diverged | remote-has-unfetched-commits
sync_state() {
  local l=$1 r=$2
  if [ -z "$r" ]; then
    echo "not-pushed"
  elif [ "$l" = "$r" ]; then
    echo "in-sync"
  elif ! git cat-file -e "${r}^{commit}" 2>/dev/null; then
    echo "remote-has-unfetched-commits"
  elif git merge-base --is-ancestor "$r" "$l"; then
    echo "ahead $(git rev-list --count "$r..$l")"
  elif git merge-base --is-ancestor "$l" "$r"; then
    echo "behind $(git rev-list --count "$l..$r")"
  else
    echo "diverged"
  fi
}

# local_branch: the current branch, or "(detached)"
local_branch() {
  git symbolic-ref --quiet --short HEAD 2>/dev/null || echo "(detached)"
}

# earlier_failures BRANCH HEAD_SHA: one line "earlier_failures: none" or "earlier_failures: <sha7> <workflow>/<job>[, ...]".
# Lists failed workflow runs on the heads of BRANCH older than HEAD_SHA, back to (not including) the newest earlier head on which
# every run was green. Per head, a workflow counts by its latest run (a re-run that passed clears an earlier failure). A red run
# that a later push hid is still a failure somebody must read. Job names come from `gh run view` when it answers, else the
# workflow name alone. gh failing prints "earlier_failures: unknown (...)", never an error.
earlier_failures() {
  local runs sel line sha id wf jobs
  if ! runs=$(GH_QUIET=1 gh_get "listing the runs of $1" gh run list --branch "$1" --limit 100 --json databaseId,headSha,conclusion,workflowName,createdAt); then
    echo "earlier_failures: unknown (gh run list failed)"
    return 0
  fi
  # Heads are ordered by their first run, so re-running an old head does not move it ahead of later ones. Per workflow the
  # latest finished, not cancelled run decides: every workflow cancels the run on the previous head when a push arrives, so a
  # cancelled run is no failure. But a workflow with only cancelled or unfinished runs leaves the head unknown: it lists
  # nothing and is never the all-green cut-off that ends the scan (PR 26 review).
  # At the list's limit the oldest head may have lost some of its runs to the cut, so it can never be the cut-off (PR 26
  # review, round 3): it lists only what is there and stays unknown.
  if ! sel=$(jq -r --arg head "$2" '
    def ok: IN("success", "skipped", "neutral");
    (length >= 100) as $full |
    map(select(.headSha != $head))
    | group_by(.headSha)
    | map({sha: .[0].headSha, at: (map(.createdAt) | min),
           wfs: (group_by(.workflowName)
                 | map(map(select((.conclusion // "") != "" and .conclusion != "cancelled"))
                       | if length == 0 then {state: "unknown"} else (max_by(.createdAt) + {state: "done"}) end))})
    | sort_by(.at) | reverse
    | (if $full and length > 0 then .[-1].partial = true else . end)
    | .[]
    | if (.partial | not) and all(.wfs[]; .state == "done" and (.conclusion | ok)) then "GREEN" else
        (.sha[0:7] as $s | .wfs[] | select(.state == "done" and (.conclusion | ok | not))
         | "\($s)\t\(.databaseId)\t\(.workflowName)") end' <<<"$runs" 2>/dev/null); then
    echo "earlier_failures: unknown (could not parse gh run list)"
    return 0
  fi
  local out=() cut=no
  while IFS=$'\t' read -r sha id wf; do
    [ -n "$sha" ] || continue
    if [ "$sha" = "GREEN" ]; then
      cut=yes
      break
    fi
    jobs=$(GH_QUIET=1 gh_get "reading run $id" gh run view "$id" --json jobs --jq '.jobs[] | select(.conclusion == "failure") | .name') || jobs=""
    if [ -n "$jobs" ]; then
      while IFS= read -r j; do out+=("$sha $wf/$j"); done <<<"$jobs"
    else
      out+=("$sha $wf")
    fi
  done <<<"$sel"
  # The run list stops at its limit: without an all-green cut-off inside it, older failures may lie beyond it (PR 26 review).
  local note=""
  if [ "$cut" = "no" ] && [ "$(jq length <<<"$runs")" -ge 100 ]; then
    note="older runs not read (more than 100, no all-green head among them)"
  fi
  if [ "${#out[@]}" -eq 0 ]; then
    if [ -n "$note" ]; then echo "earlier_failures: unknown ($note)"; else echo "earlier_failures: none"; fi
  else
    local joined=${out[0]}
    local item
    for item in "${out[@]:1}"; do joined+=", $item"; done
    echo "earlier_failures: $joined${note:+; $note}"
  fi
}

# copilot_quota: prints "ok", "exhausted (resets <date>)" or "unknown". Reads the account's premium-request quota for Copilot
# (`gh api copilot_internal/user`, quota_snapshots.premium_interactions.has_quota; round 4 F7, the user's find). The endpoint is
# undocumented, so any error or an unexpected shape reads "unknown", never an error.
copilot_quota() {
  local j
  if ! j=$(GH_QUIET=1 GH_STOP_RE='HTTP 4[0-9][0-9]' gh_get "reading the Copilot quota" gh api copilot_internal/user); then
    echo "unknown"
    return 0
  fi
  jq -r 'try (.quota_snapshots.premium_interactions.has_quota) catch null as $q
    | if $q == true then "ok"
      elif $q == false then "exhausted (resets \((try .quota_reset_date_utc catch null) // "unknown"))"
      else "unknown" end' <<<"$j" 2>/dev/null || echo "unknown"
}
