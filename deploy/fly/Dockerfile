# syntax=docker/dockerfile:1
# Every Ops AI image, built from the repo root. Stages:
#   python-base       the Python workspace (every service's dependencies and source); shared by every service image
#   platform, agents, tools, models, kb, files, documents
#                     one image per service: python-base plus its command, port, health check and a non-root user;
#                     the workflow worker is the agents image run with `python -m ops_agents.api.worker`
#   console           the console, built once with placeholder URLs that its start script swaps for the container's
#   opa, proxy        tools-service's policy engine with the policy built in; the one origin in front (Caddy)
#   runtime           Fly's one image running everything under deploy/host/ops_host.py (kept last: Fly builds it)
# Per-service:  docker build -f deploy/fly/Dockerfile --target agents -t ops-ai/agents .   (deploy/compose/app.yaml)
# Fly:          docker build -f deploy/fly/Dockerfile --build-arg OPS_PUBLIC_ORIGIN=<origin> .
#
# Behind a company package mirror (docs/deploy/install.md, "Behind a company mirror"): every download goes through a build argument, and an argument
# left empty keeps the public default. IMAGE_REGISTRY prefixes every base image (end it with a slash); NPM_CONFIG_REGISTRY,
# COREPACK_NPM_REGISTRY, UV_DEFAULT_INDEX, UV_PYTHON_INSTALL_MIRROR, OPS_RUNNER_WASM_URL, APT_MIRROR and APK_MIRROR the rest.

ARG IMAGE_REGISTRY=
FROM ${IMAGE_REGISTRY}node:22-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS node-image
FROM ${IMAGE_REGISTRY}caddy:2.11.9@sha256:0c2243efcf437ab7f7a978f1027fcf0d4f9be8a75df27b1b3fbc5dbe0ffa8cf0 AS caddy-image
FROM ${IMAGE_REGISTRY}openpolicyagent/opa:1.21.4-static@sha256:47f93480b09e24c220ae75f1e9133585ba6d698059951668d35e6a4fc32ebc82 AS opa-image
FROM ${IMAGE_REGISTRY}ghcr.io/astral-sh/uv:0.8.4@sha256:40775a79214294fb51d097c9117592f193bcfdfc634f4daa0e169ee965b10ef0 AS uv-image

# The console's JavaScript is built on the build machine's own platform: `next build` under emulation (an arm64 laptop
# building for amd64 Fly machines) dies with a segfault. Its output is platform-free apart from sharp, which only
# next/image's optimizer loads; the console does not use it, so the console stage drops it.
FROM --platform=$BUILDPLATFORM ${IMAGE_REGISTRY}node:22-bookworm-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS console-deps
ARG NPM_CONFIG_REGISTRY=
ARG COREPACK_NPM_REGISTRY=
WORKDIR /app
# The pnpm version is the one package.json names; corepack fetches it once here from COREPACK_NPM_REGISTRY, and pnpm
# then installs from NPM_CONFIG_REGISTRY. Both stay in this build stage, which no shipped image copies from.
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN corepack enable \
 && ${COREPACK_NPM_REGISTRY:+env COREPACK_NPM_REGISTRY=$COREPACK_NPM_REGISTRY} corepack prepare --activate \
 && if [ -n "$NPM_CONFIG_REGISTRY" ]; then echo "registry=$NPM_CONFIG_REGISTRY" >> /root/.npmrc; fi
COPY apps/console/package.json apps/console/
COPY apps/embed/package.json apps/embed/
COPY packages/usecase-runner/package.json packages/usecase-runner/
# The console calls services through the generated SDK; its `prepare` script builds it during the install.
COPY sdk/typescript sdk/typescript
RUN pnpm install --frozen-lockfile --filter @ops-ai/console...
COPY apps/console apps/console
# What's new and Coming next, read by next.config.ts into the build.
COPY changelog changelog
COPY roadmap.json roadmap.json
ENV NEXT_TELEMETRY_DISABLED=1 NODE_OPTIONS=--max-old-space-size=3072

# Fly's console: service URLs baked for the one public origin it serves, every area through Caddy on that origin;
# models-service has no browser caller and is not routed.
FROM console-deps AS console-fly
ARG OPS_PUBLIC_ORIGIN
RUN test -n "$OPS_PUBLIC_ORIGIN" || { echo "build with --build-arg OPS_PUBLIC_ORIGIN=https://<host>"; exit 1; }
ENV NEXT_PUBLIC_AUTH_PROVIDER=platform \
    NEXT_PUBLIC_OPS_PLATFORM_API_URL=${OPS_PUBLIC_ORIGIN}/api/platform \
    NEXT_PUBLIC_OPS_CHAT_API_URL=${OPS_PUBLIC_ORIGIN}/api/agents \
    NEXT_PUBLIC_OPS_CASES_API_URL=${OPS_PUBLIC_ORIGIN}/api/agents \
    NEXT_PUBLIC_OPS_REGISTRY_API_URL=${OPS_PUBLIC_ORIGIN}/api/agents \
    NEXT_PUBLIC_OPS_TOOLS_API_URL=${OPS_PUBLIC_ORIGIN}/api/tools \
    NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL=${OPS_PUBLIC_ORIGIN}/api/kb \
    NEXT_PUBLIC_OPS_FILES_API_URL=${OPS_PUBLIC_ORIGIN}/api/files \
    NEXT_PUBLIC_OPS_DOCUMENTS_API_URL=${OPS_PUBLIC_ORIGIN}/api/documents \
    NEXT_PUBLIC_OPS_MODELS_API_URL=${OPS_PUBLIC_ORIGIN}/api/models
# The version What's new shows (next.config.ts): the build has no .git, so stg_deploy.sh passes the tag and commit.
ARG OPS_VERSION=
ARG OPS_COMMIT=
ARG OPS_BRANCH=
RUN pnpm --filter @ops-ai/console exec next build

# The portable console: every URL variable the console reads is set to its placeholder (console-build.ts), so the
# build takes the HTTP path for every area; deploy/images/console-start.mjs writes the real URLs in at start.
FROM console-deps AS console-build
ENV NEXT_PUBLIC_AUTH_PROVIDER=platform \
    NEXT_PUBLIC_OPS_PLATFORM_API_URL=http://ph-next-public-ops-platform-api-url.invalid \
    NEXT_PUBLIC_OPS_CHAT_API_URL=http://ph-next-public-ops-chat-api-url.invalid \
    NEXT_PUBLIC_OPS_CASES_API_URL=http://ph-next-public-ops-cases-api-url.invalid \
    NEXT_PUBLIC_OPS_REGISTRY_API_URL=http://ph-next-public-ops-registry-api-url.invalid \
    NEXT_PUBLIC_OPS_TOOLS_API_URL=http://ph-next-public-ops-tools-api-url.invalid \
    NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL=http://ph-next-public-ops-knowledge-api-url.invalid \
    NEXT_PUBLIC_OPS_FILES_API_URL=http://ph-next-public-ops-files-api-url.invalid \
    NEXT_PUBLIC_OPS_DOCUMENTS_API_URL=http://ph-next-public-ops-documents-api-url.invalid \
    NEXT_PUBLIC_OPS_MODELS_API_URL=http://ph-next-public-ops-models-api-url.invalid \
    OPS_CONSOLE_STANDALONE=1
ARG OPS_VERSION=
ARG OPS_COMMIT=
ARG OPS_BRANCH=
RUN pnpm --filter @ops-ai/console exec next build

FROM node-image AS console
WORKDIR /app
# The traced server and the static assets it serves; .next-pristine stays as built and each start copies it to .next.
COPY --from=console-build /app/apps/console/.next/standalone ./
COPY --from=console-build /app/apps/console/.next/static apps/console/.next-pristine/static
RUN mv apps/console/.next/* apps/console/.next-pristine/ && rmdir apps/console/.next \
 && find /app/node_modules -maxdepth 3 \( -name 'sharp*' -o -name '@img+sharp*' \) -exec rm -rf {} +
# The container only runs node. The npm bundled in the base image carries its own cross-spawn, which the image scan
# flags (CVE-2026-137199, fixed in 7.1.0); with npm gone there is nothing to patch.
RUN rm -r /usr/local/lib/node_modules/npm && rm /usr/local/bin/npm /usr/local/bin/npx
COPY packages/usecase-runner/src/console-build.ts packages/usecase-runner/src/console-build.ts
COPY deploy/images/console-start.mjs deploy/images/console-start.mjs
RUN useradd --system --uid 10001 --home-dir /app ops && chown -R ops:ops /app/apps/console
USER ops
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3016
EXPOSE 3016
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3016/login').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node", "--experimental-strip-types", "--no-warnings", "/app/deploy/images/console-start.mjs"]

FROM ${IMAGE_REGISTRY}python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS python-base
ARG APT_MIRROR=
ARG UV_DEFAULT_INDEX=
ARG OPS_RUNNER_WASM_URL=
# tesseract for scanned pages in knowledge sources and documents (ops_ingest[ocr]), with orientation data to turn a
# sideways scan upright; pandoc converts Word, HTML, ODT and RTF to Markdown for extraction (ops_documents.markdown).
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g; s|http://security.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates pandoc tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd \
 && apt-get clean && find /var/lib/apt/lists -type f -delete
COPY --from=uv-image /uv /usr/local/bin/uv
WORKDIR /app
# Editable workspace installs: settings find each service's seed and policy files under the repo tree.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PYTHON=/usr/local/bin/python3.12
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY services services
# The SDK is a workspace member (it carries the `opsai` command), so a frozen sync needs its project too.
COPY sdk/python sdk/python
RUN --mount=type=cache,target=/root/.cache/uv ${UV_DEFAULT_INDEX:+env UV_DEFAULT_INDEX=$UV_DEFAULT_INDEX} uv sync --frozen --no-dev
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# runner-service's CPython for WASI, pinned by SHA-256 in settings: fetched at build, so no machine fetches it
# when it starts.
RUN [ -n "$OPS_RUNNER_WASM_URL" ] || unset OPS_RUNNER_WASM_URL; python -m ops_runner.fetch

# Outside plugins an install adds, each at the commit deploy/plugins.json pins (the built-in ones are in
# builtin-plugins/, copied below); a mounted OPS_PLUGINS_DIR replaces them. A pin that does not fetch or validate stops
# the build. The service and runtime stages copy this one folder, so the two cannot ship different plugins.
FROM python-base AS plugins
COPY deploy/plugins.json deploy/plugins.json
COPY deploy/images/bake_plugins.py deploy/images/bake_plugins.py
RUN mkdir -p /app/plugins && python deploy/images/bake_plugins.py --into /app/plugins

# What every service image adds: the deploy scripts, a non-root user owning /data (files and knowledge bytes), and the
# listen address every container needs so the others reach it.
FROM python-base AS service
COPY deploy deploy
COPY --from=plugins /app/plugins /app/plugins
COPY builtin-plugins /app/builtin-plugins
ENV OPS_PLUGINS_DIR=/app/plugins OPS_BUILTIN_PLUGINS_DIR=/app/builtin-plugins
# The runner writes wasmtime's compiled-module cache beside its Python build, so the service user owns that folder.
RUN useradd --system --uid 10001 --home-dir /app ops && mkdir -p /data && chown ops:ops /data \
 && chown -R ops:ops /app/.data/runner
USER ops
ENV OPS_BIND_HOST=0.0.0.0 OPS_ENVIRONMENT=production OPS_AUTH_MODE=platform
ENTRYPOINT ["/app/deploy/images/entrypoint.sh"]

FROM service AS platform
EXPOSE 8710 8711
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8710/v1/health"]
CMD ["python", "-m", "ops_platform"]

# The workflow worker runs from this image too: command `python -m ops_agents.api.worker`, health check
# `python /app/deploy/images/healthcheck.py db` (it serves no port).
FROM service AS agents
EXPOSE 8700
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8700/health"]
CMD ["python", "-m", "ops_agents.api"]

FROM service AS tools
EXPOSE 8720
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8720/health"]
CMD ["python", "-m", "ops_tools"]

FROM service AS models
EXPOSE 8730
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8730/health"]
CMD ["python", "-m", "ops_models"]

FROM service AS kb
EXPOSE 8740
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8740/health"]
CMD ["python", "-m", "ops_kb"]

FROM service AS files
EXPOSE 8750
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8750/health"]
CMD ["python", "-m", "ops_files"]

FROM service AS documents
EXPOSE 8760
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8760/health"]
CMD ["python", "-m", "ops_documents"]

# Code tools' functions: Python on WASM with no network; tools-service is its only caller.
FROM service AS runner
EXPOSE 8770
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/images/healthcheck.py", "http://127.0.0.1:8770/health"]
CMD ["python", "-m", "ops_runner"]

# The converter worker: draws every office and text upload (Word, OpenDocument, RTF, HTML, spreadsheets, decks) as PDF with LibreOffice (MPL-2.0) for documents-service. It opens
# untrusted files, so it carries no service code or keys and runs with no network out (docs/deploy/converter.md).
# Packages are pinned to what the base image's digest resolves; raise them together with the digest, since Debian
# drops a superseded security version from its mirror. Carlito and Caladea are metric-compatible with Calibri and
# Cambria, so a Word file keeps its line breaks and pages.
FROM ${IMAGE_REGISTRY}python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS converter
ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g; s|http://security.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer=4:7.4.7-1+deb12u14 \
      libreoffice-impress=4:7.4.7-1+deb12u14 libreoffice-calc=4:7.4.7-1+deb12u14 fonts-liberation=1:1.07.4-11 fonts-dejavu-core=2.37-6 \
      fonts-crosextra-carlito=20220224-1 fonts-crosextra-caladea=20200211-1 fonts-noto-core=20201225-1 \
 && apt-get clean && find /var/lib/apt/lists -type f -delete
RUN useradd --system --uid 10001 --home-dir /home/ops --create-home ops
COPY deploy/images/converter/server.py deploy/images/converter/relay.py /app/
USER 10001
WORKDIR /app
ENV OPS_CONVERTER_PORT=8770 OPS_CONVERTER_HOST=0.0.0.0
EXPOSE 8770
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/health', timeout=2).status == 200 else 1)"]
CMD ["python", "/app/server.py"]

# tools-service's policy engine with its policy built in, so an install needs no copy of the repo.
FROM opa-image AS opa
COPY services/tools-service/policy /policy
USER 10001
EXPOSE 8181
CMD ["run", "--server", "--addr", "0.0.0.0:8181", "--log-level", "error", "/policy"]

# The one origin in front of the services (deploy/fly/Caddyfile, each upstream from OPS_UPSTREAM_*).
FROM caddy-image AS proxy
COPY deploy/fly/Caddyfile /etc/caddy/Caddyfile
# The image gives caddy a file capability to bind ports below 1024; the proxy listens on 8080, and a binary with file
# capabilities will not start where every capability is dropped (Kubernetes' drop ALL), so it is removed.
ARG APK_MIRROR=
RUN if [ -n "$APK_MIRROR" ]; then sed -i "s|https://dl-cdn.alpinelinux.org|$APK_MIRROR|g" /etc/apk/repositories; fi \
 && apk add --no-cache libcap && setcap -r /usr/bin/caddy && apk del libcap \
 && adduser -D -u 10001 ops && chown -R ops /config /data
USER ops
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/api/platform/v1/health"]

# SQL Server tooling: the workspace with Microsoft's ODBC Driver 18 and sqlcmd, so deploy/database/mssql_live.py
# installs and compares the SQL Server bundle from Linux and no driver goes on a laptop.
FROM python-base AS test-mssql
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl gnupg \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft.gpg \
 && echo "deb [signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" \
      > /etc/apt/sources.list.d/mssql-release.list \
 && apt-get update && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 mssql-tools18 unixodbc \
 && apt-get clean && find /var/lib/apt/lists -type f -delete
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen
COPY deploy deploy

# The DBA's PostgreSQL scripts for this commit (deploy/database/schema.py ddl: roles.sql, bundle.sql, grants.sql,
# manifest.json), so an install from a clone or registry needs no uv, pg_dump or scratch server of its own (install.sh
# --db-mode dba copies /db/postgres out). The chains migrate a throwaway PostgreSQL 17 inside the build, on the build
# machine's own platform: the SQL is the same for every platform, and migrating under emulation only costs time.
# uv for the build machine's platform: a plain COPY --from an image takes the target's, which runs under emulation and
# fetches that platform's Python.
FROM --platform=$BUILDPLATFORM ${IMAGE_REGISTRY}ghcr.io/astral-sh/uv:0.8.4@sha256:40775a79214294fb51d097c9117592f193bcfdfc634f4daa0e169ee965b10ef0 AS uv-build

# PostgreSQL 17 with pgvector: the schema creates the vector extension (kb_0021), which the plain postgres image lacks.
FROM --platform=$BUILDPLATFORM ${IMAGE_REGISTRY}pgvector/pgvector:pg17-bookworm@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8 AS db-scripts-build
ARG UV_DEFAULT_INDEX=
ARG UV_PYTHON_INSTALL_MIRROR=
COPY --from=uv-build /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_INSTALL_DIR=/opt/uv-python
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY services services
COPY sdk/python sdk/python
# An ARG is in the RUN environment even when empty, and uv reads an empty UV_PYTHON_INSTALL_MIRROR as a relative
# download URL ("relative URL without a base"), so it is removed unless a mirror was given.
RUN --mount=type=cache,target=/root/.cache/uv { [ -n "$UV_PYTHON_INSTALL_MIRROR" ] || unset UV_PYTHON_INSTALL_MIRROR; } \
 && uv python install 3.12 && ${UV_DEFAULT_INDEX:+env UV_DEFAULT_INDEX=$UV_DEFAULT_INDEX} uv sync --frozen --no-dev --python 3.12 \
 && chmod -R a+rX /opt/uv-python
COPY deploy deploy
RUN mkdir -p /out/postgres && chown -R postgres /out
USER postgres
ARG OPS_COMMIT=unversioned
ENV PYTHONDONTWRITEBYTECODE=1 OPS_COMMIT=$OPS_COMMIT
RUN initdb -D /tmp/pg -A trust -U postgres >/dev/null \
 && pg_ctl -D /tmp/pg -o "-c listen_addresses=127.0.0.1 -k /tmp" -w start >/dev/null \
 && /app/.venv/bin/python deploy/database/schema.py ddl --server postgresql://postgres@127.0.0.1:5432/postgres \
      --ref . --out /out/postgres >/dev/null \
 && pg_ctl -D /tmp/pg -m fast -w stop >/dev/null

FROM scratch AS db-scripts
COPY --from=db-scripts-build /out /db

# The risk team lab's two node packages (playwright-core drives the image's Chromium; nothing downloads a browser).
FROM node-image AS risklab-deps
ARG NPM_CONFIG_REGISTRY=
WORKDIR /lab
COPY experiments/risk-team/package.json experiments/risk-team/package-lock.json ./
RUN ${NPM_CONFIG_REGISTRY:+env NPM_CONFIG_REGISTRY=$NPM_CONFIG_REGISTRY} npm ci --ignore-scripts --omit=dev --no-audit --no-fund

FROM python-base AS runtime
ARG UV_DEFAULT_INDEX=
# libstdc++ for node. LibreOffice (Writer, Impress and Calc, at the converter stage's pins) and Chromium for the risk
# team lab's generators, which draw decks, letters and workbooks as PDF (experiments/risk-team).
ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g; s|http://security.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 libreoffice-writer=4:7.4.7-1+deb12u14 \
      libreoffice-impress=4:7.4.7-1+deb12u14 libreoffice-calc=4:7.4.7-1+deb12u14 chromium fonts-liberation=1:1.07.4-11 \
      fonts-dejavu-core=2.37-6 fonts-crosextra-carlito=20220224-1 fonts-crosextra-caladea=20200211-1 \
 && apt-get clean && find /var/lib/apt/lists -type f -delete
# The account the converter process runs as (deploy/fly/processes.toml): the same uid as the converter image's, with a
# home for LibreOffice. It owns nothing under /app or /data, and no other process runs as it.
RUN useradd --system --uid 10001 --user-group --home-dir /home/converter --create-home converter
# plans/ is present only when experiments/bake-plans.sh ran before the build (stg_deploy.sh copies it in).
COPY experiments /app/experiments
COPY --from=risklab-deps /lab/node_modules /app/experiments/risk-team/node_modules
RUN --mount=type=cache,target=/root/.cache/uv ${UV_DEFAULT_INDEX:+env UV_DEFAULT_INDEX=$UV_DEFAULT_INDEX} \
      uv pip install --python /app/.venv/bin/python -r /app/experiments/risk-team/requirements.txt
RUN mkdir -p /usr/share/fonts/truetype/risk-lab \
 && cp /app/experiments/risk-team/generators/fonts/blocks-container/*.ttf /usr/share/fonts/truetype/risk-lab/ \
 && fc-cache -f >/dev/null
COPY --from=caddy-image /usr/bin/caddy /usr/local/bin/caddy
COPY --from=opa-image /opa /usr/local/bin/opa
COPY --from=node-image /usr/local/bin/node /usr/local/bin/node
COPY --from=console-fly /app/node_modules node_modules
COPY --from=console-fly /app/apps/console apps/console
COPY deploy deploy
COPY --from=plugins /app/plugins /app/plugins
COPY builtin-plugins /app/builtin-plugins
ENV OPS_PLUGINS_DIR=/app/plugins OPS_BUILTIN_PLUGINS_DIR=/app/builtin-plugins NODE_ENV=production
EXPOSE 8080
ENTRYPOINT ["/app/deploy/fly/entrypoint.sh"]
