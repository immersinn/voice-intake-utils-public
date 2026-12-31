## 1. Decisions and contract

- [ ] 1.1 Fold the answers from `questions/round-1-review-category.md` into all artifacts before implementing; record resolved decisions and tests in `design.md`.
- [ ] 1.2 Add the `create_new` single-decision contract, action/history handling and any needed migration with a history-preserving downgrade guard.
- [ ] 1.3 API and migration tests: existing history remains readable, existing actions retain their behavior, invalid action/request shapes and a `new`-bucket create are rejected, and downgrade cannot silently lose new-action history.

## 2. Atomic review decision

- [ ] 2.1 Create a human-origin version-1 category and assign it from high/low review in the existing transaction; preserve classifier facts, assignment history, review signals, stale checks and lock order.
- [ ] 2.2 API tests: high and low success, replacement of an earlier assignment, history and version provenance, original suggestion unchanged, review signals and privacy, no automatic re-tag and future classifier snapshot includes the new category.
- [ ] 2.3 API tests: invalid and reserved fields, active/inactive duplicates, concurrent same-name creation, stale decision after review or re-tag, and transaction failure leave no partial category, review or assignment; exercise both review/re-tag orderings.

## 3. Review UI

- [ ] 3.1 Add an accessible create-and-assign form to high/low review, preserving the existing new-proposal form, inline validation, cancel, busy state, queue refresh and review signals.
- [ ] 3.2 UI (Vitest) tests: high/low submission, `new` behavior unchanged, cancel, field and stale errors, concurrent-submit prevention, and unsaved form state across selection changes and polling.
- [ ] 3.3 Playwright e2e test: create and assign from review, confirm the category and resulting assignment/history, and exercise an invalid-name correction using a throwaway stack; run the new test three times locally before CI.

## 4. Gate

- [ ] 4.1 Run the applicable automated gates and architecture-docs materiality check; update the review interface, data model and runbook as needed.
- [ ] 4.2 Prepare UAT for human-only judgment: whether the create-and-assign wording and form placement are understandable and accessible in the review workflow.
