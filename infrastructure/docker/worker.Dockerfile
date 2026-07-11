# Worker image: Celery. Gains ffmpeg in Milestone 3 and ML deps (faster-whisper)
# in Milestone 4 — kept separate from the API image so those never bloat it
# (ADR-0001). Build context is backend/.
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev --extra worker

COPY src ./src
RUN uv sync --frozen --no-dev --extra worker

FROM python:3.12-slim

# ffmpeg/ffprobe are the media engine (Milestone 3). This is why the worker
# image is separate from the API image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Whisper model downloads cache under ~/.cache (mounted as a named volume in
# compose so models survive restarts). The dir must exist app-owned in the
# image: Docker seeds a fresh named volume from the image path's ownership —
# without this the mountpoint appears root-owned and the non-root worker
# gets EACCES on first model download.
# Fixed numeric UID/GID: Kubernetes' runAsNonRoot check cannot verify a
# named user, only a numeric one.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --create-home --gid app app \
    && mkdir -p /home/app/.cache && chown -R app:app /home/app/.cache
WORKDIR /app
COPY --from=builder --chown=app:app /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app

# The queue is a deployment-time decision: compose/k8s pass -Q per service.
CMD ["celery", "-A", "media_platform.worker.celery_app:celery_app", "worker", "--loglevel=INFO"]
