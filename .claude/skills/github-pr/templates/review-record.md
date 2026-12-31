# Review record: {{kind}} of {{head7}}

<!-- Written by `deploy/review-record.py new`; the facts below come from git. Fill in the three sections and the verdict, then
run `deploy/review-record.py check <this file>`, and commit the record. A pending, empty or not-run record means the review
did not happen (round 6 F5). Round is the branch's count of code-review records written by `new`; a fourth round in a window (opened by the user's approval or by a round whose record passed) needs the user's go-ahead, recorded under Approved. -->

Kind: {{kind}}
Target: {{target}}
Base: {{base}}
Head: {{head}}
Since: {{since}}
Round: {{round}}
Approved: {{approved}}
Date: {{date}}
Verdict: pending

<!-- Verdict: replace `pending` with `pass` (nothing to fix) or `findings` (at least one bullet under Findings), or `not-run`
if the review did not happen. -->

## Diff files

{{diff_files}}

## Files reviewed

<!-- One bullet per file the review read, `- path`. Every file under Diff files must appear here. -->

## Findings

<!-- One bullet per finding, with what was done about it: `fixed in <sha>`, `replied`, or `accepted: <reason>`. Leave empty
only when the verdict is pass. -->
