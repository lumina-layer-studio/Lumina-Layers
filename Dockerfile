# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS web
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /build/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
COPY frontend/patches/ ./patches/
RUN --mount=type=cache,target=/pnpm/store corepack pnpm install --frozen-lockfile --store-dir=/pnpm/store
COPY frontend/ ./
COPY electron/splash-text.json ../electron/
COPY tests/fixtures/magnet_layer_contract.json tests/fixtures/project_payload_conformance.json ../tests/fixtures/
RUN corepack pnpm build

FROM ghcr.io/astral-sh/uv:0.13.7 AS uv
FROM python:3.14-slim-trixie AS runtime
ENV PATH="/app/.venv/bin:$PATH" \
    UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data/home XDG_DATA_HOME=/data/share \
    LUMINA_API_HOST=0.0.0.0 LUMINA_API_PORT=8000 \
    LUMINA_SERVE_FRONTEND_DIST=1 \
    LUMINA_SETTINGS_PATH=/data/settings/user_settings.json \
    LUMINA_MATERIALS_DIR=/data/materials \
    LUMINA_CUSTOM_LUT_DIR=/data/lut/Custom \
    LUMINA_CLOUD_LUT_DIR=/data/lut/Cloud \
    LUMINA_RUNTIME_CACHE_DIR=/data/cache \
    NUMBA_CACHE_DIR=/data/cache/numba \
    LUMINA_LOG_DIR=/data/logs

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libgl1 libglib2.0-0t64 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 lumina \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /data/home lumina \
    && install -d -o lumina -g lumina /data /data/home /data/share /data/settings \
        /data/materials /data/lut /data/lut/Custom /data/lut/Cloud /data/cache /data/logs /app/output

WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --python /usr/local/bin/python3.14 --no-default-groups \
    && /app/.venv/bin/python -c "import cv2, lumina_svg_core, fatcat_metadata, neroued_3mf"
COPY . ./
COPY --from=web /build/frontend/dist/ ./frontend/dist/
ENV PYTHONPATH=/app
USER lumina
EXPOSE 8000
CMD ["/app/.venv/bin/python", "api_server.py"]
