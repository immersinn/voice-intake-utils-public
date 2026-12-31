# SPDX-License-Identifier: AGPL-3.0-or-later
# Images built from this file (build context is the repo root):
#   vi-py   (the last stage, so the default target): API, migrate and CLI; carries no model.
#   worker  (`--target worker`): vi-py's runtime plus the pinned speech model in /opt/models/fluid-speech-pro (ADR-0006).
# Both share the `runtime` stage, so the big model layer sits below the OS-refresh layer and a rebuild reuses it.

# Model stage: stdlib only, so a plain python image runs the fetch script. The revision and every file's size and sha256
# come from deploy/model-pins.json; the script verifies each file and writes the .complete marker last.
FROM python:3.14-slim-trixie AS model
COPY deploy/fetch-model.py deploy/model-pins.json /tmp/model/
RUN python3 -I /tmp/model/fetch-model.py --pins /tmp/model/model-pins.json --dest /opt/models/fluid-speech-pro \
    && chmod -R a=rX /opt/models

FROM python:3.14-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ ./src/
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.14-slim-trixie AS runtime
ARG HOST_UID=1000
ARG HOST_GID=1000
# libgomp1: OpenMP runtime used by the onnxruntime inside sherpa-onnx.
# `apt-get upgrade` picks up Debian security fixes the base image has not rebuilt with yet.
# pip is removed: uv built the venv, and pip's vendored copies of msgpack/urllib3 are what
# the image scan would otherwise flag.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip \
    && groupadd --gid "${HOST_GID}" vi \
    && useradd --uid "${HOST_UID}" --gid "${HOST_GID}" --create-home --shell /usr/sbin/nologin vi
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
# The image ships the project, so it carries the licence and the third-party notices (task 10.7).
COPY LICENSE NOTICE /usr/share/doc/voiceintake/
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1

# worker: the model, read-only and root-owned, below the OS-refresh layer (the 2.7 GB layer stays cached across rebuilds).
FROM runtime AS worker
COPY --from=model --chown=0:0 /opt/models/fluid-speech-pro /opt/models/fluid-speech-pro
# OS_REFRESH (round 5 F5): the security upgrade again as its own last root layer, so a new value re-runs only it
# (seconds) and the layers above stay cached; `make images` and CI pass a new value per build, the stacks one per day.
ARG OS_REFRESH=none
RUN echo "os refresh ${OS_REFRESH}" && apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
USER vi
CMD ["vi", "--help"]

# vi-py: last, so a build without --target makes it.
FROM runtime AS vi-py
# OS_REFRESH (round 5 F5): the security upgrade again as its own last root layer, so a new value re-runs only it
# (seconds) and the layers above stay cached; `make images` and CI pass a new value per build, the stacks one per day.
ARG OS_REFRESH=none
RUN echo "os refresh ${OS_REFRESH}" && apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
USER vi
CMD ["vi", "--help"]
