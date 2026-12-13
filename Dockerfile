# ── Frontend build ─────────────────────────────────────────
FROM node:20-alpine AS frontend

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ── Python deps & package ──────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /app
RUN pip install --no-cache-dir uv
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/

RUN uv venv /app/.venv && \
    uv pip install --python /app/.venv/bin/python ".[all,traderepublic]"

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
