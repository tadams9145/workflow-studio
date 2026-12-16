ARG STUDIO_PYTHON_BASE=python:3.12-slim-bookworm
ARG STUDIO_UV_BASE=ghcr.io/astral-sh/uv:0.11.16
ARG STUDIO_UI_PLATFORM=${BUILDPLATFORM}
FROM scratch AS offline-cache

FROM --platform=${STUDIO_UI_PLATFORM} node:22.23.2-bookworm-slim AS ui
WORKDIR /build/studio-ui
COPY studio-ui/package.json studio-ui/package-lock.json ./
RUN --mount=type=bind,from=offline-cache,target=/offline \
    if [ -d /offline/npm/_cacache ]; then \
        mkdir /tmp/npm-cache && cp -R /offline/npm/_cacache /tmp/npm-cache/ \
        && npm ci --cache /tmp/npm-cache --offline --no-audit --no-fund \
        && rm -rf /tmp/npm-cache; \
    else npm ci --no-audit --no-fund; fi
COPY studio-ui/index.html studio-ui/tsconfig.json studio-ui/vite.config.ts ./
COPY studio-ui/src ./src
COPY packages/workflow-studio-client/package.json ../packages/workflow-studio-client/package.json
COPY packages/workflow-studio-client/src ../packages/workflow-studio-client/src
RUN npm run build

FROM ${STUDIO_UV_BASE} AS uv

FROM ${STUDIO_PYTHON_BASE} AS wheels
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_NO_CACHE=1 \
    LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
WORKDIR /build
COPY pyproject.toml uv.lock ./
COPY apps/finance-review-desk/backend/pyproject.toml apps/finance-review-desk/backend/
COPY packages/workflow-studio-sdk packages/workflow-studio-sdk
COPY packages/workflow-studio-server packages/workflow-studio-server
COPY packages/workflow-studio-synthetic packages/workflow-studio-synthetic
COPY scripts/build_api_docs.py scripts/build_api_docs.py
COPY scripts/build_guides.py scripts/build_guides.py
COPY scripts/prepare_hosted_dependencies.py scripts/prepare_hosted_dependencies.py
COPY docs/guides docs/guides
RUN --mount=type=bind,from=offline-cache,target=/offline \
    if [ -d /offline/wheels ]; then \
        export UV_OFFLINE=1 UV_NO_INDEX=1 UV_FIND_LINKS=/offline/wheels; \
    fi \
    && uv export --locked --no-dev --package workflow-studio-server --extra hosted --extra postgres \
        --no-emit-workspace -o /tmp/studio.txt \
    && uv venv /opt/venv \
    && uv pip install --python /opt/venv/bin/python --require-hashes -r /tmp/studio.txt \
    && uv build --wheel --package workflow-studio-sdk --out-dir /wheels \
    && uv build --wheel --package workflow-studio-synthetic --out-dir /wheels \
    && rm packages/workflow-studio-server/src/workflow_studio_server/server.py \
    && uv build --wheel --package workflow-studio-server --out-dir /wheels \
    && uv pip install --python /opt/venv/bin/python --no-deps /wheels/*.whl \
    && /opt/venv/bin/python scripts/prepare_hosted_dependencies.py \
    && uv pip check --python /opt/venv/bin/python \
    && rm /opt/venv/bin/workflow-studio
RUN /opt/venv/bin/python -c 'import os, runpy, secrets, sys; os.environ["STUDIO_STORE_MAC_KEY"] = secrets.token_hex(32); sys.argv = ["scripts/build_api_docs.py", "--output", "/api-docs"]; runpy.run_path(sys.argv[0], run_name="__main__")'
# The guides link to other documents that this image does not hold; the tests check those on the tree.
RUN /opt/venv/bin/python scripts/build_guides.py --output /guides --skip-repository-links

FROM wheels AS production-dependencies
# The synthetic data package is a development and test tool only (06-SPECS section 12).
RUN uv pip uninstall --python /opt/venv/bin/python workflow-studio-synthetic \
    && /opt/venv/bin/python scripts/prepare_hosted_dependencies.py --production \
    && uv pip check --python /opt/venv/bin/python

# Start from a clean base so removed build payloads cannot survive in shipped layers.
FROM ${STUDIO_PYTHON_BASE} AS production
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false \
    STUDIO_PROFILE=production STUDIO_SIGN_IN_MODE=entra-token STUDIO_TELEMETRY=azure-monitor \
    STUDIO_LISTEN_HOST=0.0.0.0 STUDIO_PORT=8080 STUDIO_UI_DIRECTORY=/app/studio-ui/dist
WORKDIR /app
RUN groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin studio
COPY --from=production-dependencies /opt/venv /opt/venv
COPY --from=ui /build/studio-ui/dist /app/studio-ui/dist
COPY --from=wheels /api-docs /app/studio-ui/dist/api-docs
COPY --from=wheels /guides /app/studio-ui/dist/guides
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "workflow_studio_server.hosted"]

# Keep the default target as the tester image used by the transfer and smoke gates.
FROM ${STUDIO_PYTHON_BASE} AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false \
    STUDIO_SIGN_IN_MODE=entra STUDIO_LISTEN_HOST=0.0.0.0 STUDIO_PORT=8080 \
    BROKER_MODEL_ADAPTER=scripted STUDIO_DATABASE=/var/lib/studio/studio.sqlite3 \
    STUDIO_UI_DIRECTORY=/app/studio-ui/dist
WORKDIR /app
RUN groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin studio \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/studio
COPY --from=wheels /opt/venv /opt/venv
COPY --from=ui /build/studio-ui/dist /app/studio-ui/dist
COPY --from=wheels /api-docs /app/studio-ui/dist/api-docs
COPY --from=wheels /guides /app/studio-ui/dist/guides
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "workflow_studio_server.hosted"]
