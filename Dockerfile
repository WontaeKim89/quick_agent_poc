# Agent API + chat UI (same origin). Domain is chosen at runtime: AGENT=domains/<name>
FROM node:22-slim AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --silent
COPY ui/ ./
RUN npx vite build

FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" APP_ENV=staging
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY wl/ wl/
COPY config/ config/
COPY domains/ domains/
COPY infra/ops.py ops.py
RUN uv sync --frozen --no-dev
COPY --from=ui /ui/dist ui/dist
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "wl.api:app", "--host", "0.0.0.0", "--port", "8000"]
