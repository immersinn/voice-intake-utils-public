## What changed

<!-- One short paragraph. -->

## Tasks closed

<!-- tasks.md ids, e.g. 0.6, 0.7 -->

Docs: <!-- updated files, or "none: <reason>" from the architecture-docs-sync materiality check -->

## Before opening a pull request

- [ ] `make check` (or `make pre-pr` at a phase gate) passes (ruff incl. `S` rules, format, pyright, tests with coverage, eslint, Vitest, actionlint, gitleaks, `trivy fs`); changed lines at 95 % coverage and the package total has not dropped; each `# pragma: no cover` has a reason
- [ ] `code-review` skill run on the diff and findings addressed
- [ ] `ci-review` skill run if the diff touches any path listed in AGENTS.md, "Before opening a pull request", item 2 (workflows, Makefile, Dockerfiles, dev container, pre-commit config, protect-main.sh)
- [ ] `architecture-docs-sync` materiality check done
- [ ] If the diff touches the API, the CLI, file handling, the device mount, secrets or dependencies: `security-review` skill run
- [ ] Any accepted finding is in the tool's ignore file with a reason and an expiry of at most 30 days, and indexed in `security/README.md`
- [ ] PR description written from this template, including review and scan results

## Review and scan results

<!-- code-review, security-review, make check output summary -->
