#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Reply to a review comment and optionally resolve its thread. WRITES to GitHub (unless --dry-run).
#   deploy/gh/pr-reply.sh PR COMMENT_ID BODY_FILE [--resolve THREAD_ID] [--dry-run]
# PR must be all digits (anything else is refused before any gh call). COMMENT_ID is the first (top-level) comment of the thread
# and THREAD_ID its GraphQL id (PRRT_...); both are printed by deploy/gh/pr-threads.sh. BODY_FILE holds the reply text: what was
# fixed (commit and test) or why nothing was changed. Write it to a file instead of the command line so quotes and backticks
# survive. The script checks, with read-only calls, that the
# comment and the thread belong to PR, then posts the reply and resolves the thread through GraphQL resolveReviewThread.
# Resolve a thread only after its finding is fixed or answered with a reason.
# Exit codes: 0 done (or --dry-run checked and would proceed); 1 refused; 2 usage or gh error.
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

dry=0
thread=""
positional=()
want_thread=0
for arg in "$@"; do
  if [ "$want_thread" -eq 1 ]; then
    thread=$arg
    want_thread=0
    continue
  fi
  case "$arg" in
    -h | --help)
      usage "$0"
      exit 0
      ;;
    --dry-run) dry=1 ;;
    --resolve) want_thread=1 ;;
    -*) die "unknown argument: $arg" ;;
    *) positional+=("$arg") ;;
  esac
done
[ "$want_thread" -eq 0 ] || die "--resolve needs a thread id"
[ "${#positional[@]}" -eq 3 ] || die "usage: pr-reply.sh PR COMMENT_ID BODY_FILE [--resolve THREAD_ID] [--dry-run]"
pr=${positional[0]}
comment=${positional[1]}
body_file=${positional[2]}
need_pr_number "$pr"
[[ $comment =~ ^[0-9]+$ ]] || die "COMMENT_ID must be a number, got '$comment'"
[ -z "$thread" ] || [[ $thread =~ ^PRRT_[A-Za-z0-9_-]+$ ]] || die "THREAD_ID must look like PRRT_..., got '$thread'"
[ -s "$body_file" ] || die "BODY_FILE '$body_file' is missing or empty"

gh_init
PR=$pr

refuse() {
  echo "REFUSED: $*. Nothing was sent." >&2
  exit 1
}

# The comment must belong to this PR and be a top-level comment (GitHub does not nest replies to replies).
info=$(gh api "repos/$REPO/pulls/comments/$comment" 2>/dev/null) || refuse "review comment $comment not found in $REPO"
[[ $(jq -r '.pull_request_url' <<<"$info") == */pulls/$PR ]] || refuse "comment $comment belongs to another PR ($(jq -r '.pull_request_url' <<<"$info"))"
parent=$(jq -r '.in_reply_to_id // ""' <<<"$info")
[ -z "$parent" ] || refuse "comment $comment is itself a reply; reply to the top-level comment $parent"

resolved=""
if [ -n "$thread" ]; then
  # shellcheck disable=SC2016  # $id is a GraphQL variable, not shell
  tinfo=$(gh api graphql -f id="$thread" -f query='
    query($id: ID!) {
      node(id: $id) {
        ... on PullRequestReviewThread {
          isResolved
          pullRequest { number }
          comments(first: 100) { nodes { databaseId } }
        }
      }
    }' --jq .data.node) || refuse "cannot read thread $thread"
  [ "$(jq -r '.pullRequest.number // ""' <<<"$tinfo")" = "$PR" ] || refuse "thread $thread is not a review thread of PR $PR"
  jq -e --argjson c "$comment" '.comments.nodes | map(.databaseId) | index($c) != null' <<<"$tinfo" >/dev/null ||
    refuse "comment $comment is not in thread $thread"
  resolved=$(jq -r '.isResolved' <<<"$tinfo")
fi

endpoint="repos/$REPO/pulls/$PR/comments/$comment/replies"
echo "reply to comment $comment on PR $PR: $(wc -c <"$body_file") bytes from $body_file"
echo "  $(tr -s '[:space:]' ' ' <"$body_file" | cut -c1-200)"
if [ "$dry" -eq 1 ]; then
  echo "dry-run: would POST $endpoint"
  if [ -n "$thread" ] && [ "$resolved" = "true" ]; then
    echo "dry-run: thread $thread is already resolved; it would only get the reply"
  elif [ -n "$thread" ]; then
    echo "dry-run: would then run GraphQL resolveReviewThread(threadId: $thread)"
  fi
  echo "Nothing was sent."
  exit 0
fi

url=$(gh api -X POST "$endpoint" -F "body=@$body_file" --jq .html_url)
echo "replied: $url"
if [ -n "$thread" ]; then
  if [ "$resolved" = "true" ]; then
    echo "thread $thread was already resolved"
  else
    # shellcheck disable=SC2016  # $id is a GraphQL variable, not shell
    gh api graphql -f id="$thread" -f query='
      mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id isResolved } } }' \
      --jq '.data.resolveReviewThread.thread | "resolved: \(.id) isResolved=\(.isResolved)"'
  fi
fi
