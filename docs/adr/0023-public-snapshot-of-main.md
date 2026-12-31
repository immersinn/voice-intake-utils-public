# ADR-0023: Publish reviewed snapshots of `main` to a public repository with Actions turned off

- Status: Accepted (2026-12-30) · Supersedes: — · Change: publish-public-snapshot · Round: plan of 2026-12-30 (design D1 to D7)
- Context: The owner's articles link to this repository, which is private. Its history and some tracked files hold real voice notes, quotes from them and a recording log, so it cannot be made public. CI is expensive, yet readers should see the workflow files.
- Decision: `immersinn/voice-intake-utils-public` receives one generated commit per published state of `main`. `deploy/publish/manifest.txt` is an allowlist in which excludes always win; `deploy/publish/build_snapshot.py` reads the files from the commit and refuses unsafe content; gitleaks scans the result; `.github/workflows/publish-public.yml` pushes it with a deploy key that can write only there. GitHub Actions is turned off in the public repository's settings, and the workflow files are published unchanged.
- Consequences:
  - Anything merged to `main` under an included path becomes public. The checks catch kinds of content, not private meaning; the pull request is the review.
  - A new top-level path stays private until the manifest names it, and a private file listed by name fails the build when it is renamed. UAT files, excluded by a glob, are also refused by their title.
  - The public repository has no development history, and changes made there are overwritten.
  - Tests that need a real recording skip in the public copy.
- Alternatives considered:
  - Making this repository public after rewriting its history: destroys the links between records and commits, and one missed blob is permanent.
  - A denylist: every new file would be public until someone noticed.
  - Another name for the public default branch, so that `push: [main]` does not match: the weekly schedule follows the default branch and the pull request triggers have no branch filter.
  - An `if:` guard on every job: changes the files readers came to see, and skipped runs still appear.
