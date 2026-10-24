FROM node:20.20.2-bookworm-slim AS frontend
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
RUN npm ci --ignore-scripts
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.12.15 AS uv
FROM python:3.11.16-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.11.16-slim-bookworm
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/opt PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app
COPY --from=build --chown=app:app /app/.venv /app/.venv
COPY --from=frontend --chown=app:app /web/dist /app/frontend
COPY --chown=app:app backend/logging.json backend/alembic.ini ./
COPY --chown=app:app backend/migrations ./migrations
COPY --chown=app:app deploy/appliance/__init__.py deploy/appliance/storage.py deploy/appliance/configuration.py deploy/appliance/initialization.py deploy/appliance/setup_service.py deploy/appliance/setup_code.py deploy/appliance/origins.py deploy/appliance/web.py deploy/appliance/launch.py /opt/appliance/
COPY --chown=app:app deploy/bundle/control.py deploy/bundle/runtime.py /opt/bundle/
COPY deploy/bundle/REDIS-LICENSE.txt deploy/bundle/POSTGRES-LICENSE.txt /usr/share/doc/api-platform/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=6 CMD ["python", "-c", "import http.client; c=http.client.HTTPConnection('127.0.0.1',8000,timeout=3); c.request('GET','/healthz'); r=c.getresponse(); raise SystemExit(0 if r.status == 200 else 1)"]
ENTRYPOINT ["python", "-m", "appliance.launch"]
CMD ["serve"]
