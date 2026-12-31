#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# List the review threads that need an answer, plus the findings that live only in the latest Copilot review body (read-only).
#   deploy/gh/pr-threads.sh [PR] [--all] [--full] [--review ID]
# PR must be all digits (anything else is refused) and defaults to the pull request of the current branch.
#   (default)  unresolved threads: thread id, comment id, path:line, author, first ~300 characters of the first comment
#   --all      also the resolved threads
#   --full     do not trim the comment bodies or the review-body findings
#   --review   read the body of that Copilot review id instead of the latest one
# After the threads: the verdict and summary of the latest Copilot review, and its "previously missed issues" section (code
# that did not change since the last review, so no thread exists for it). Triage those too: they are not in the thread list.
# Reply with deploy/gh/pr-reply.sh COMMENT_ID.
# gh reads are tried up to 3 times (lib.sh gh_get); one that still fails prints `error: <what>: <gh message>` and exits 2 (round 5 F8).
# Exit codes: 0 printed; 2 usage or gh error.
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pr_arg=""
all=0
full=0
review_id=""
want_id=0
for arg in "$@"; do
  if [ "$want_id" -eq 1 ]; then
    [[ $arg =~ ^[0-9]+$ ]] || die "--review needs a numeric review id, got '$arg'"
    review_id=$arg
    want_id=0
    continue
  fi
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    --all) all=1 ;;
    --full) full=1 ;;
    --review) want_id=1 ;;
    -*) die "unknown argument: $arg" ;;
    *)
      need_pr_number "$arg"
      pr_arg=$arg
      ;;
  esac
done

[ "$want_id" -eq 0 ] || die "--review needs a review id"
gh_init
resolve_pr "$pr_arg"
require_pr
fetch_pr || exit 2 # lib.sh has printed why (round 5 F8)
head_sha=$(jq -r .headRefOid <<<"$PRJ")

max=300
[ "$full" -eq 0 ] || max=100000
threads=$(threads_json)
total=$(jq 'length' <<<"$threads")
open=$(jq '[.[] | select(.isResolved | not)] | length' <<<"$threads")
echo "pr: $PR  threads: $total  unresolved: $open  head: ${head_sha:0:7}"

jq -r --argjson all "$all" --argjson max "$max" '
  .[] | select($all == 1 or (.isResolved | not))
  | (.comments.nodes[0] // {}) as $c
  | "thread=\(.id) comment=\($c.databaseId // "?") \($c.path // "?"):\($c.line // $c.originalLine // "?") @\($c.author.login // "?")"
    + (if .isOutdated then " [outdated]" else "" end) + (if .isResolved then " [resolved]" else "" end)
    + (if .comments.totalCount > 1 then " replies=\(.comments.totalCount - 1)" else "" end),
    "  " + (($c.body // "") | gsub("\\s+"; " ") | if length > $max then .[0:$max] + "..." else . end)' <<<"$threads"
[ "$open" -gt 0 ] || [ "$all" -eq 1 ] || echo "(no unresolved threads)"

reviews=$(copilot_reviews_json)
if [ "$(jq length <<<"$reviews")" -eq 0 ]; then
  echo
  echo "copilot review: none"
  exit 0
fi
if [ -n "$review_id" ]; then
  reviews=$(jq --argjson id "$review_id" '[.[] | select(.id == $id)]' <<<"$reviews")
  [ "$(jq length <<<"$reviews")" -gt 0 ] || die "no Copilot review with id $review_id on PR $PR"
fi
review_sha=$(jq -r 'last.commit_id' <<<"$reviews")
on_head=older
[ "$review_sha" = "$head_sha" ] && on_head="head"
echo
echo "copilot review: id=$(jq -r 'last.id' <<<"$reviews") at $(jq -r 'last.submitted_at' <<<"$reviews") on ${review_sha:0:7} ($on_head)"

# The body is HTML: drop zero-width spaces, turn the severity badge into [High], decode the common entities.
body=$(jq -r 'last.body // ""' <<<"$reviews" | LC_ALL=C sed -E '
  s/\xe2\x80\x8b//g
  s#<picture>.*alt="([A-Za-z]+) severity".*</picture>#[\1]#
  s/&lt;/</g; s/&gt;/>/g; s/&quot;/"/g; s/&#39;/'"'"'/g; s/&amp;/\&/g')
verdict=$(grep -m1 '^### ' <<<"$body" | sed 's/^### *//' || true)
summary=$(awk '/^### /{h=1; next} h && NF && !/^</{print; exit}' <<<"$body")
echo "verdict: ${verdict:-?}"
echo "summary: ${summary:-?}"

missed=$(awk -v max="$max" '
  st == 0 { if ($0 ~ /<summary>.*[Mm]issed/) { st = 1; depth = 1; t = $0; gsub(/<[^>]*>/, "", t); print t } ; next }
  {
    line = $0
    opens = gsub(/<details/, "&", line)
    closes = gsub(/<\/details>/, "&", line)
    depth += opens - closes
    if (depth <= 0) exit
    t = $0
    gsub(/<[^>]*>/, "", t)
    if (t ~ /^[ \t]*$/) next
    if (length(t) > max) t = substr(t, 1, max) "..."
    print ($0 ~ /<summary>/ ? "- " : "  ") t
  }' <<<"$body")
if [ -n "$missed" ]; then
  echo "$missed"
else
  echo "(no \"previously missed\" section in this review body)"
fi
