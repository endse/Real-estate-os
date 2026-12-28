# The whole product in one image. Build from the repository root:
#   docker build -f deploy/Dockerfile -t realestate-os .

FROM node:26.15.1-bookworm-slim AS web-base
RUN npm install --global pnpm@12.18.0
WORKDIR /web
COPY apps/web/package.json apps/web/pnpm-lock.yaml apps/web/pnpm-workspace.yaml ./

FROM web-base AS web-build
RUN pnpm install --frozen-lockfile
COPY apps/web ./
# Fixed into the build: the web server's own /api rewrite. Caddy sends /api to the API before it.
ENV API_URL=http://127.0.0.1:8100 NEXT_TELEMETRY_DISABLED=1
RUN node node_modules/next/dist/bin/next build && rm -rf .next/cache

FROM web-base AS web-deps
RUN pnpm install --prod --frozen-lockfile

FROM ghcr.io/astral-sh/uv:0.12.1 AS uv

FROM python:3.13.18-slim-bookworm AS py-deps
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app/backend
COPY services/backend/pyproject.toml services/backend/uv.lock ./
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
RUN uv sync --frozen --no-dev

FROM caddy:2.11.9-alpine AS caddy

FROM python:3.13.18-slim-bookworm
# libatomic1 is for node.
RUN apt-get update -qq && apt-get install -qq --no-install-recommends libatomic1 >/dev/null \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall --yes --quiet pip \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp \
        --shell /usr/sbin/nologin app

COPY --from=web-base /usr/local/bin/node /usr/local/bin/node
COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
# Fail the build, not the start, if either cannot run here.
RUN node --version && caddy version

WORKDIR /app/backend
COPY --from=py-deps /app/backend/.venv ./.venv
COPY services/backend/alembic.ini ./
COPY services/backend/app ./app
COPY services/backend/migrations ./migrations

WORKDIR /app/web
COPY --from=web-deps /web/node_modules ./node_modules
COPY --from=web-build /web/.next ./.next
COPY --from=web-build /web/public ./public
COPY apps/web/package.json apps/web/next.config.ts ./

COPY deploy/Caddyfile deploy/start.py deploy/prepare_db.py deploy/crm.py /app/deploy/
RUN printf '#!/bin/sh\nexec /app/backend/.venv/bin/python /app/deploy/crm.py "$@"\n' \
        > /usr/local/bin/crm && chmod 755 /usr/local/bin/crm

RUN mkdir -p /data .next/cache && chown app:app /data .next/cache

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 DATA_DIR=/data PORT=10000
EXPOSE 10000
STOPSIGNAL SIGTERM
# Starts as root only to take ownership of the disk. Every process it runs is the user "app".
CMD ["/app/backend/.venv/bin/python", "/app/deploy/start.py"]
