FROM python:3.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# The OCR runtime reports usage to its maker abroad unless told not to.
ENV ORT_DISABLE_TELEMETRY=1
WORKDIR /srv/backend
COPY backend/requirements.lock .
RUN pip install -r requirements.lock

# Lint and tests. Compose mounts the repo at /repo.
FROM base AS tools
COPY backend/requirements-dev.lock .
RUN pip install -r requirements-dev.lock
ENV MYPY_CACHE_DIR=/tmp/mypy RUFF_CACHE_DIR=/tmp/ruff
WORKDIR /repo/backend

FROM base AS runtime
RUN useradd --create-home --uid 10001 app && install -d -o app -g app /data/files
COPY backend/app app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
