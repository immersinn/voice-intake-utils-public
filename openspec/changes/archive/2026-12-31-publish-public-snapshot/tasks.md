## 1. Public repository

- [x] 1.1 Create `immersinn/voice-intake-utils-public` empty, with issues, wiki and projects off, and turn Actions off before any push.
- [x] 1.2 Add the write-enabled deploy key (its private half only as `PUBLIC_REPO_DEPLOY_KEY` in the environment `public-publish`, limited to `main`) and `PUBLIC_REPO`; delete the local key; add the rulesets "Protect main history" and "Publish only".

## 2. What is published

- [x] 2.1 Read every selected planning, review, doc and test-text file for private content; put anything that needs the owner's call in a question round.
- [x] 2.2 `deploy/publish/manifest.txt` with the reviewed includes and excludes.

## 3. Snapshot builder

- [x] 3.1 `deploy/publish/build_snapshot.py`: selection from a commit, content checks, link check, file list, no output on failure.
- [x] 3.2 Unit tests (temporary git repositories): each scenario of "Only allowlisted files are published", "Unsafe content blocks the snapshot" (gitleaks excepted) and "Links do not lead to unpublished files"; bypasses: exclude above include, renamed audio, symlink, a path with spaces, a stale pattern.
- [x] 3.3 Unit test on this repository's own `HEAD` and manifest: no recording, real manifest or UAT file; every workflow file present.
- [x] 3.4 `make public-snapshot`: build into `.throwaway/public-snapshot/` and scan it with the pinned gitleaks.

## 4. Push and workflow

- [x] 4.1 `deploy/publish/push-snapshot.sh`: run-count check, clone, replace the tree, one commit, push without force.
- [x] 4.2 Unit tests against a local bare repository and a fake `gh`: first publish, update with a deleted file, nothing changed, one existing run refused, unreadable count refused, author and message.
- [x] 4.3 `.github/workflows/publish-public.yml`: dry-run default, `main` head only, `PUBLISH_ON_MERGE`, private repository only, artifact.
- [x] 4.4 `deploy/ci-consistency.py`: the publish workflow has no pull request or schedule trigger, keeps its repository guard and its dry-run default, and pins the same gitleaks version; unit tests with each one broken.

## 5. A snapshot that stands on its own

- [x] 5.1 `raw-data/manifest.example.csv` with invented rows, allowed in `.gitignore`; unit test that its header equals `MANIFEST_COLUMNS` and that no row is in the real manifest.
- [x] 5.2 Real-audio tests skip only in a snapshot (design D7); `fresh-run.sh`, `compare-smoke.sh` and `throwaway-stack.sh` stop with a clear message when a recording is missing; unit tests for both.
- [x] 5.3 README: what the public copy is, that CI runs only in the private repository, and which files are left out.
- [x] 5.4 Check: the unit suite passes inside a built snapshot.

## 6. Docs and gate

- [x] 6.1 `docs/`: ADR-0023, `security.md` (what leaves the machine), `physical.md` (workflow), `runbook.md` (publish, rotate the key, switch off), through `architecture-docs-sync`.
- [x] 6.2 Local gate, `code-review`, `ci-review`, `security-review`, CI green.
- [x] 6.3 The owner approves the file list and contents of the built snapshot (judgement call).
- [x] 6.4 Handoff with the steps after the merge: dry run, first publish, fresh-clone check, run count zero, `PUBLISH_ON_MERGE`, the link in the article.
