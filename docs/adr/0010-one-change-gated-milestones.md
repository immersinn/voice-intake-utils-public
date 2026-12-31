# ADR-0010: One change delivered in gated milestones with CI and quality gates

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 4 Q5 (resolved decision 19); 5 Q1-Q9 (resolved 23-31)
- Context: The scope spans transfer, transcription, tagging, review and a UI. Splitting into several OpenSpec changes would fragment shared decisions (IDs, categories, state); one big-bang delivery would hide problems until the end. Quality and security checks should exist from the first commit.
- Decision: One change, five milestones: 0 repo and CI skeleton; 1 stack, transfer, admin panel; 2 transcription and UI; 3 tagging, review and categories with UI; 4 end-to-end and docs. Each milestone ships its UI and ends with a gate: CI green, the `architecture-docs-sync` checklist, a UAT checklist on real data and feedback in `questions/uat-m<N>.md`. CI (GitHub Actions) is built up per milestone with lint, types, tests with coverage, gitleaks, ruff `S`, Semgrep and Trivy; merge-blocking policy, Renovate, conventional commits and branch protection are defined in design D19; branching is one `spec/<change>` branch per change with a `phase/<change>/<N>` branch per milestone merged into it at the gate, and one PR into `main` per change (design row 35). Milestone 4 closes with a written security review.
- Consequences:
  - Working, user-tested software at each gate; later milestones only add CI jobs.
  - Gates need the user's time on real data.
  - Merge policy, ignore-file expiry (30 days) and coverage ratchet must be maintained.
  - `docs/` must be kept current at every gate.
- Alternatives considered:
  - Multiple OpenSpec changes per phase: fragments shared decisions.
  - Single delivery at the end: late feedback.
  - Bandit, pip-audit, npm audit: redundant with ruff and Trivy.
  - SARIF upload to code scanning: paid for private repositories.
