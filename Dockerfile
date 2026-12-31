# ── Frontend build ─────────────────────────────────────────
FROM node:20-alpine AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ── Python deps & package ──────────────────────────────────
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# The versions in uv.lock, which the tests ran with. A change in src/ does not install them again.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-editable --extra all --extra traderepublic --no-install-project
COPY src/ ./src/
RUN uv sync --locked --no-editable --extra all --extra traderepublic

# ── Runtime ────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

COPY alembic.ini ./
COPY alembic/ ./alembic/
COPY --from=frontend /frontend/dist ./frontend/dist

EXPOSE 8000

CMD ["python", "-m", "savingstracker.main"]
