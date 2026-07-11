# API image: FastAPI + uvicorn. Deliberately small — no ffmpeg, no ML
# dependencies (ADR-0001). Build context is backend/.
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependency layer first: cached until pyproject/uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev --extra api

COPY src ./src
RUN uv sync --frozen --no-dev --extra api

FROM python:3.12-slim

# Fixed numeric UID/GID: Kubernetes' runAsNonRoot check cannot verify a
# named user, only a numeric one.
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app app
WORKDIR /app
COPY --from=builder --chown=app:app /app /app
COPY --chown=app:app alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app

EXPOSE 8000
CMD ["uvicorn", "media_platform.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
