# ADR-0019: AGPL-3.0-or-later, with a dependency licence check

- Status: Accepted (2026-11-21; confirmed by the user 2026-11-22, round 12 Q4 (a) + (c) and Q5 (a), round 14 Q3 (a)) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 12 Q4 and Q5, design row 62
- Context: The project needs a licence before anyone else can read or reuse it, and the user asked for a copyleft one. The stack is a web UI and API, so network use is the usual way software is run. Dependencies ship in the images and have to be compatible with the chosen licence.
- Decision: The project is licensed `AGPL-3.0-or-later` (`LICENSE`, `NOTICE`, `pyproject.toml`, `ui/package.json`), copyright "Copyright (C) 2026 immersinn <immersinn@gmail.com>", and one `SPDX-License-Identifier: AGPL-3.0-or-later` line as the first line of every hand-written code file, checked by `deploy/spdx-check.py` (`make spdx-check`, in `make check`; round 12 Q4, round 14 Q3). Both images carry `LICENSE` and `NOTICE` in `/usr/share/doc/voiceintake/`. `deploy/license-check.py` (`make license-check`, in `make check` and the CI `ui-lint` job; `make license-check-image` in `make pre-pr`) reads declared licences with the Trivy version the Makefile pins and judges them against `security/licenses.toml`: a strict allowlist for runtime Python and npm packages, a wider one for dev tools, and `[[exceptions]]` entries that need a reason. A package with no or unclassifiable licence fails. Detail: `docs/licensing.md`.
- Consequences:
  - A new dependency with an incompatible or unknown licence fails CI until it is replaced or excepted with a reason.
  - The check inherits Trivy's idea of a package's declared licence; it is not a legal review.
  - Anyone who runs a modified copy for other users over a network must offer them the source (AGPL section 13); for a local single-user tool this has no practical effect.
  - A new code file without the header fails `make check`; `python3 deploy/spdx-check.py --fix` adds it.
- Alternatives considered:
  - GPL-3.0-or-later: does not cover serving the app over a network.
  - A legal name instead of the git user name, or full per-file copyright notices: more upkeep for no extra information with one holder and no vendored source. (Per-file SPDX headers were first rejected here and then adopted as one checked line, at the user's request.)
  - `pip-licenses` and `license-checker-rseidelsohn`: two new dev tools with two allowlists; Trivy is already pinned and also scans the images.
