# SPDX-License-Identifier: AGPL-3.0-or-later
# Dev container image. CI and deploy/*.Dockerfile are the reference; this image
# exists to match them (Python 3.14, Node 26 via the feature, uv, gitleaks, trivy, actionlint).
FROM mcr.microsoft.com/devcontainers/base:debian

# Keep in step with Makefile (GITLEAKS_VERSION, TRIVY_VERSION, ACTIONLINT_VERSION), security.yml and ci.yml.
ARG GITLEAKS_VERSION=8.30.1
ARG TRIVY_VERSION=0.76.2
ARG ACTIONLINT_VERSION=1.7.12
# The shellcheck bundled in rhysd/actionlint:${ACTIONLINT_VERSION}; bump both together. shellcheck publishes no
# checksum file, so the sums are recorded here.
ARG SHELLCHECK_VERSION=0.11.0
ARG SHELLCHECK_SHA256_AMD64=8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198
ARG SHELLCHECK_SHA256_ARM64=12b331c1d2db6b9eb13cfca64306b1b157a86eb69db83023e261eaa7e7c14588
ARG TARGETARCH

RUN apt-get update \
    && apt-get install -y --no-install-recommends make git curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

# gitleaks, trivy, actionlint and shellcheck (called by actionlint on run: steps): pinned official release tarballs.
RUN set -eux; \
    case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
      amd64) gl=x64; tv=64bit; al=amd64; sc=x86_64; scsum="$SHELLCHECK_SHA256_AMD64" ;; \
      arm64) gl=arm64; tv=ARM64; al=arm64; sc=aarch64; scsum="$SHELLCHECK_SHA256_ARM64" ;; \
      *) echo "unsupported arch" >&2; exit 1 ;; \
    esac; \
    tmp="$(mktemp -d)"; cd "$tmp"; \
    gbase="https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}"; \
    curl -fsSLO "${gbase}/gitleaks_${GITLEAKS_VERSION}_linux_${gl}.tar.gz"; \
    curl -fsSLO "${gbase}/gitleaks_${GITLEAKS_VERSION}_checksums.txt"; \
    sha256sum --check --ignore-missing "gitleaks_${GITLEAKS_VERSION}_checksums.txt"; \
    tar -xzf "gitleaks_${GITLEAKS_VERSION}_linux_${gl}.tar.gz" -C /usr/local/bin gitleaks; \
    tbase="https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}"; \
    curl -fsSLO "${tbase}/trivy_${TRIVY_VERSION}_Linux-${tv}.tar.gz"; \
    curl -fsSLO "${tbase}/trivy_${TRIVY_VERSION}_checksums.txt"; \
    sha256sum --check --ignore-missing "trivy_${TRIVY_VERSION}_checksums.txt"; \
    tar -xzf "trivy_${TRIVY_VERSION}_Linux-${tv}.tar.gz" -C /usr/local/bin trivy; \
    abase="https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}"; \
    curl -fsSLO "${abase}/actionlint_${ACTIONLINT_VERSION}_linux_${al}.tar.gz"; \
    curl -fsSLO "${abase}/actionlint_${ACTIONLINT_VERSION}_checksums.txt"; \
    sha256sum --check --ignore-missing "actionlint_${ACTIONLINT_VERSION}_checksums.txt"; \
    tar -xzf "actionlint_${ACTIONLINT_VERSION}_linux_${al}.tar.gz" -C /usr/local/bin actionlint; \
    sbase="https://github.com/koalaman/shellcheck/releases/download/v${SHELLCHECK_VERSION}"; \
    curl -fsSLO "${sbase}/shellcheck-v${SHELLCHECK_VERSION}.linux.${sc}.tar.xz"; \
    echo "${scsum}  shellcheck-v${SHELLCHECK_VERSION}.linux.${sc}.tar.xz" | sha256sum --check; \
    tar -xJf "shellcheck-v${SHELLCHECK_VERSION}.linux.${sc}.tar.xz" --strip-components=1 -C /usr/local/bin "shellcheck-v${SHELLCHECK_VERSION}/shellcheck"; \
    cd /; rm -rf "$tmp"; \
    gitleaks version; trivy --version; actionlint -version; shellcheck --version

# uv version is literal: Dockerfile --from does not expand ARGs. Keep in step with uv.lock tooling.
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /usr/local/bin/

# Pre-create cache dirs so the named volumes mounted there inherit vscode ownership.
RUN mkdir -p /home/vscode/.cache/uv /home/vscode/.npm \
    && chown -R vscode:vscode /home/vscode/.cache /home/vscode/.npm

USER vscode
RUN uv python install 3.14
