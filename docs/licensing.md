# Licensing

Status: implemented (M4, task 10.7)

VoiceIntake is licensed under the GNU Affero General Public License, version 3 or (at your option) any later version (`AGPL-3.0-or-later`). The full text is in `LICENSE`; the copyright holder is immersinn ("Copyright (C) 2026 immersinn", also in `NOTICE` and the README). Source change: `openspec/changes/archive/2026-11-22-add-voiceintake-initial-scope` (task 10.7, design row 62; decisions in round 12 Q4 and Q5).

## What carries the licence

| Where | Entry |
| --- | --- |
| `LICENSE` | The canonical AGPL v3 text, unmodified |
| `pyproject.toml` | `license = "AGPL-3.0-or-later"` and the classifier `License :: OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)` (`uv build` warns that licence classifiers are deprecated under PEP 639; the classifier is kept on purpose, the SPDX expression is the authoritative field) |
| `ui/package.json` | `"license": "AGPL-3.0-or-later"` (the package stays `private`) |
| `NOTICE` | Copyright and licence pointer for the project, then the third-party notices (speech model, sherpa-onnx, the comparison baseline) |

**SPDX header policy: one line per code file.** Every hand-written code file (Python, shell, TypeScript and JavaScript, CSS, Dockerfiles, the Makefile, the Alembic template) starts with `SPDX-License-Identifier: AGPL-3.0-or-later` as a comment, after a shebang or Dockerfile parser directive if there is one. There is no per-file copyright text: `LICENSE` and `NOTICE` ("Copyright (C) 2026 immersinn <immersinn@gmail.com>") carry it. Docs, config, lockfiles, test fixtures and generated files (`ui/src/api/schema.d.ts`) are excluded; the list, with reasons, is `EXCLUDED` in `deploy/spdx-check.py`. `make spdx-check` (in `make check`, so in CI) fails for a file without the line; `python3 deploy/spdx-check.py --fix` adds it (round 12 Q4, round 14 Q3). Revisit the copyright text if a file is ever copied in from another project.

AGPL section 13 matters here only if the web UI or API were exposed to other users over a network; the project is a local, single-user tool bound to localhost, and anyone who runs a modified copy for others must offer them the source.

## Dependency licences

The rule: what ships (runtime dependencies and image contents) must be compatible with AGPL-3.0; dev-only tools (test, lint, type check, bundler tooling) are not distributed and only need to be usable.

Compatible with AGPL-3.0: permissive licences (MIT, BSD-2-Clause, BSD-3-Clause, ISC, Apache-2.0, PSF-2.0, Zlib, Unlicense, 0BSD, CC0-1.0, BlueOak-1.0.0), MPL-2.0, LGPL-2.1 and later, LGPL-3.0, and GPL-3.0 or later and AGPL-3.0. Not compatible: GPL-2.0-only, proprietary, non-commercial, SSPL, and anything unknown. The allowlist is `security/licenses.toml`.

Result of the check on 2026-11-21 (`make license-check`; counts are packages):

| Scope | Packages | Licences found |
| --- | --- | --- |
| Python runtime (`uv sync --no-dev`) | 86 | MIT 33, Apache-2.0 21, BSD-3-Clause 17, BSD-2-Clause 3, LGPL-3.0-only 2, ISC 1, MPL-2.0 1, PSF-2.0 1, dual or compound expressions 6, one declared as "as found in the LICENSE file" |
| npm runtime (`ui/package.json` `dependencies`, with their transitive packages) | 61 | MIT 52, MPL-2.0 3, Apache-2.0 1, BlueOak-1.0.0 1, Unlicense 1, ISC 1, BSD-3-Clause 1, 0BSD 1 |
| Python dev tools (`dependency-groups.dev`) | 19 more | MIT, Apache-2.0, BSD, 0BSD (chardet), PSF-style (distlib) |
| npm dev tools | 225 more | MIT, Apache-2.0, ISC, BSD-2/3-Clause, BlueOak-1.0.0, Python-2.0, CC-BY-4.0 (caniuse-lite data), `(MIT OR CC0-1.0)` |

Every non-permissive runtime licence, and why it is acceptable:

| Package | Licence | Why it is compatible |
| --- | --- | --- |
| psycopg, psycopg-binary | LGPL-3.0-only | LGPL-3.0 is GPL-3.0 plus extra permissions, so it combines with AGPL-3.0 (GPL-3.0 section 13 and the AGPL's own combination clause). It is imported unmodified as a library; its source stays available upstream. |
| certifi | MPL-2.0 | File-level copyleft; MPL-2.0 section 3.3 allows combining with (A)GPL-3.0 code. Unmodified. |
| orjson | MPL-2.0 AND (Apache-2.0 OR MIT) | As for MPL-2.0; the rest is permissive. |
| lightningcss and its two Linux binaries (npm) | MPL-2.0 | As above. Used by the Tailwind build; only its output (CSS) reaches the UI image. |
| sherpa_onnx | Apache-2.0 | Trivy cannot classify the METADATA text ("Apache licensed, as found in the LICENSE file"), so `security/licenses.toml` has an explicit entry; the wheel's LICENSE is the Apache License 2.0. Apache-2.0 is compatible with GPL-3.0 and AGPL-3.0. |
| numpy | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | All permissive. |
| BlueOak-1.0.0 (npm graceful-fs) | BlueOak-1.0.0 | Permissive, OSI-approved, no copyleft or patent-retaliation terms that conflict with AGPL. The FSF has not listed it, so this is a judgement; it is a build-time package that is not part of the UI image's content. |

Unknowns: none outstanding. The only package Trivy could not classify is `sherpa_onnx` (above). The check also fails when an installed package has no detectable licence at all, so a package cannot slip through unseen.

### Container images

The Python image (`python:3.14-slim-trixie`) contains the same 86 Python runtime packages as above (checked with `make license-check-image`). The worker image (`vi-worker`, the same base and packages) also carries the speech model files in `/opt/models/fluid-speech-pro` (below) and is covered by the same check. The UI image (`caddy:2-alpine`) contains the Caddy server (Apache-2.0) and the static UI bundle; the bundle holds React and the other runtime npm libraries listed above (all MIT, Apache-2.0 or similar).

The base images also carry operating-system packages (Debian dpkg: about 83 packages in the Python image; Alpine apk: about 32 in the UI image) under many licences, including GPL-2.0-only (for example `bash`, `coreutils`, `util-linux`) and the C library under LGPL. These are separate programs and libraries that ship next to VoiceIntake on one filesystem, which the GPL family calls aggregation: they are not linked into the project and the AGPL does not apply to them. They are counted by the image check but not gated. The base image maintainers (Docker Official Images, Debian, Alpine) carry the obligation to offer their source. Nothing in the project statically or dynamically links GPL-2.0-only code.

### Bundled data and comparison dev tools

`src/voiceintake/compare/english_spelling.json` is the British-to-American spelling map from OpenAI Whisper (`whisper/normalizers/english.json`, MIT, Copyright (c) 2022 OpenAI), vendored for the comparison metrics (design row 45). Its licence text sits beside it (`english_spelling.LICENSE`) and `NOTICE` carries the attribution, source commit and sha256. MIT is compatible with AGPL-3.0. The dev dependency group also gained `rapidfuzz` and `transformers` (without torch; design row 44) for the metrics tests and the normaliser; they are dev-only and not distributed. `transformers` brings `regex` (Apache-2.0 AND CNRI-Python) into the dev environment, covered by the scoped exception in `security/licenses.toml`, which now notes that use.

### Speech model weights

The production speech model is `FluidVoice-Labs/fluid-speech-pro-onnx` (https://huggingface.co/FluidVoice-Labs/fluid-speech-pro-onnx), pinned at commit `fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581`, licensed CC-BY-4.0 (ADR-0022). Its own `NOTICE` (at the same commit) says it is built on NVIDIA's Parakeet TDT 0.6B v3 (https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) and Moondream's Parakeet Ultra (https://huggingface.co/moondream/parakeet-ultra), both CC-BY-4.0, and asks for the attribution "Fluid Speech Pro by FluidVoice. Built on NVIDIA Parakeet TDT 0.6B v3 and Moondream Parakeet Ultra."; our `NOTICE` carries that line and names all three. The weights are data, not code: they are fetched at image build time (not committed to the repository), copied into the `vi-worker` image and loaded by sherpa-onnx as input files, never linked into the program. CC-BY-4.0 asks for attribution, which `NOTICE` gives (author, model, repository, commit, licence and link, and the base model); `NOTICE` travels in the image in `/usr/share/doc/voiceintake/`, next to the weights, and transcripts record the model name and version in their front matter (`model`, `model_version`). A permissive attribution licence on a data file places no condition on the licence of the program that reads it, and CC-BY-4.0 content may be used with (A)GPL software. The repository itself does not redistribute the weights; the worker image does, which is why the attribution sits in the image as well.

The model comparison (`vi compare`) still names the int8 Parakeet-TDT 0.6B v3 build from the sherpa-onnx release as its baseline (the identity of the transcripts made before ADR-0022) and runs NVIDIA's fp32 build of the same model as a candidate; both are CC-BY-4.0. Production no longer ships either: the `compare` service fetches its own candidate snapshots into the `compare-model-cache` volume. The attribution is in the comparison section of `NOTICE`.

## The check

`deploy/license-check.py` (stdlib Python; tests in `tests/test_license_check.py`) runs Trivy's licence scanner, using the version pinned in the `Makefile`, from the local binary or the pinned Docker image, and compares the result with `security/licenses.toml`:

- Python runtime: a throwaway environment from `uv sync --frozen --no-dev` is scanned (`trivy rootfs`). `uv.lock` records no licences, so Trivy reads the installed `*.dist-info/METADATA`; scanning `uv.lock` finds nothing.
- Python dev tools: `.venv`, when it exists, minus the runtime packages.
- npm: `trivy fs ui` reads the `license` fields from `ui/node_modules/**/package.json` (the lockfile mostly lacks them, so `npm ci` must have run). Production packages are scanned first, then again with `--include-dev-deps`; the difference is the dev tier.
- Coverage guard: an installed Python package or npm package for which Trivy found no licence fails the check.
- Images (`--image NAME`, `make license-check-image`): the Python and Node packages inside the built image, strict tier. OS packages are counted, not gated (see above).
- Compound expressions (`A AND B`, `A OR B`, `X WITH exception`) are evaluated: every `AND` operand must be allowed, one `OR` operand is enough.

A newly added dependency with a licence outside the list fails `make check` (and the CI job) with a line naming the package and licence. Resolution: replace the dependency, or read its terms and add the SPDX id to `security/licenses.toml` in the same pull request with a note here; an unclassifiable package gets an `[[exceptions]]` entry with a reason. Dev-only ids go under `[dev] extra_allowed`.

## Keeping this current

When a dependency is added or upgraded across a licence change, run `make license-check`, update the tables above, and keep `NOTICE` accurate (a new model or bundled data set needs its own attribution there). A new base image needs a line under Container images.
