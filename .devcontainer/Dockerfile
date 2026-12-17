# syntax=docker/dockerfile:1
# Workspace image for .devcontainer: Python 3.12 and uv at the versions the repo pins
# (requires-python >=3.12,<3.13; uv 0.8.4 as deploy/fly/Dockerfile). Node 22 and pnpm are installed
# below (package.json packageManager). Playwright browsers stay off unless OPS_PLAYWRIGHT=1 in
# post-create.
# Behind a company mirror (docs/deploy/install.md, "Behind a company mirror"): IMAGE_REGISTRY prefixes the base images
# (end it with a slash), and the other arguments point each download at the mirror. Empty keeps the public address.
ARG IMAGE_REGISTRY=
FROM ${IMAGE_REGISTRY}node:22.23.4-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS node-image
FROM ${IMAGE_REGISTRY}ghcr.io/astral-sh/uv:0.8.4@sha256:40775a79214294fb51d097c9117592f193bcfdfc634f4daa0e169ee965b10ef0 AS uv-image

FROM ${IMAGE_REGISTRY}mcr.microsoft.com/devcontainers/python:1-3.12-bookworm@sha256:7876580dc67fd460fd962f004cbeb480027e9bbc0657096f1087db11f9eaff39
ARG APT_MIRROR=
ARG UV_DEFAULT_INDEX=
ARG NPM_CONFIG_REGISTRY=

COPY --from=uv-image /uv /usr/local/bin/uv

USER root
# The base image's Yarn apt source is unsigned; drop it so apt-get update can run.
RUN rm -f /etc/apt/sources.list.d/yarn.list \
 && if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g; s|http://security.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
      make \
      netcat-openbsd \
      openssl \
      lsof \
      socat \
      pandoc \
      tesseract-ocr \
      tesseract-ocr-eng \
      tesseract-ocr-osd \
 && apt-get clean && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --break-system-packages ${UV_DEFAULT_INDEX:+--index-url $UV_DEFAULT_INDEX} 'fastapi==0.141.1' 'uvicorn[standard]==0.54.0' 'pydantic==2.13.5'

ENV UV_PYTHON_DOWNLOADS=never UV_PYTHON=/usr/local/bin/python3.12
# Node 22 comes from the Node image (no download from nodejs.org), pnpm at the version package.json pins from the
# npm registry in NPM_CONFIG_REGISTRY.
COPY --from=node-image /usr/local/ /usr/local/
RUN npm install -g ${NPM_CONFIG_REGISTRY:+--registry $NPM_CONFIG_REGISTRY} pnpm@10.34.5
USER vscode
WORKDIR /workspaces/ops-ai
