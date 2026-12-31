## Why

The owner writes articles about how this project is built, and readers follow a link to the repository, which is private. The
repository cannot simply be made public: its history and some tracked files hold real voice notes, quotes from them and a log of
when they were recorded. A public repository that receives reviewed snapshots of `main` gives readers the code, the plans and the
CI definitions without any of that.

## What Changes

- A public repository, `immersinn/voice-intake-utils-public`, receives one generated commit per published state of `main`. It
  never receives private commits, branches, tags or pull requests.
- An allowlist (`deploy/publish/manifest.txt`) names what is published. Files it does not name stay private.
- A snapshot builder reads the files from a commit, applies the allowlist and refuses to finish when it finds binary content,
  home paths, unknown email addresses, symlinks, oversized files or links to files that were left out. A secrets scan follows.
- A workflow in the private repository builds the snapshot and, when told to, pushes it with a deploy key that can write only to
  the public repository. It starts by hand as a dry run; publishing on each merge is switched on with a repository variable.
- GitHub Actions is turned off in the public repository. The workflow files are published unchanged and never run there.
- `raw-data/manifest.example.csv`, with invented rows, is added and published in place of the real `raw-data/manifest.csv`.
- Tests and scripts that use the committed recordings skip, or stop with a clear message, when the recordings are absent.
- The README explains what the public copy is.

## Capabilities

### New Capabilities

- `public-snapshot`: what is published from `main`, the checks that block it, how it is pushed, and what keeps workflows from
  running in the public repository.

### Modified Capabilities

- None.

## Impact

- New: `deploy/publish/`, `.github/workflows/publish-public.yml`, `raw-data/manifest.example.csv`, a `make public-snapshot` target.
- Changed: `deploy/ci-consistency.py`, `.gitignore`, `README.md`, `docs/` (security, runbook, physical architecture, ADR-0023),
  the tests and scripts that read `tests/fixtures/audio/`.
- GitHub: the public repository, one deploy key, the secret `PUBLIC_REPO_DEPLOY_KEY`, the variables `PUBLIC_REPO` and
  `PUBLISH_ON_MERGE`.
- No change to the application, its database, or the live stack. The existing `secrets` CI job gains one short step. The default `TZ` becomes `UTC`.
