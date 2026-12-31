# SPDX-License-Identifier: AGPL-3.0-or-later
# vi-compare image: the transcription-model comparison (`vi compare`), with the `compare` extra (torch CPU, transformers,
# faster-whisper). Never the production image: vi-py carries none of these. Build context is the repo root.
FROM python:3.14-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra compare --no-install-project
COPY src/ ./src/
RUN uv sync --frozen --no-dev --extra compare --no-editable

FROM python:3.14-slim-trixie
ARG HOST_UID=1000
ARG HOST_GID=1000
# libgomp1: OpenMP runtime used by onnxruntime (sherpa-onnx) and torch.
# `apt-get upgrade` picks up Debian security fixes the base image has not rebuilt with yet; pip is removed as in vi-py.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip \
    && groupadd --gid "${HOST_GID}" vi \
    && useradd --uid "${HOST_UID}" --gid "${HOST_GID}" --create-home --shell /usr/sbin/nologin vi
WORKDIR /app
# The `compare-model-cache` named volume mounts here; Docker seeds an empty volume with this directory's owner, so
# `vi compare fetch-models` (user vi) can write into it.
RUN install -d -o vi -g vi /app/compare-model-cache
COPY --from=builder /app/.venv /app/.venv
COPY LICENSE NOTICE /usr/share/doc/voiceintake/
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/app/compare-model-cache
# OS_REFRESH (round 5 F5): the security upgrade again as its own last root layer, so a new value re-runs only it
# (seconds) and the layers above stay cached; `make images` and CI pass a new value per build, the stacks one per day.
ARG OS_REFRESH=none
RUN echo "os refresh ${OS_REFRESH}" && apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
USER vi
CMD ["vi", "compare", "--help"]
# Last, so the dependency layers above stay cached when only the commit changes. The image has no .git; the run manifest
# records this as the tool's git commit.
ARG GIT_COMMIT=unknown
ENV VI_GIT_COMMIT=$GIT_COMMIT
