# BondCore backend (API, ingestion, CLI, tests). Exact dependency versions from requirements.lock.
#   docker build -t bondcore .
#   docker run --rm bondcore bondcore demo          # one-command run on bundled sample data (no DB needed)
FROM python:3.13.5-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    BONDCORE_ENV=docker

WORKDIR /app
RUN useradd --create-home --uid 10001 bondcore

COPY requirements.lock ./
RUN pip install -r requirements.lock

COPY pyproject.toml README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
COPY data ./data
COPY tests ./tests
COPY benchmarks ./benchmarks
COPY docker/entrypoint.sh ./docker/entrypoint.sh
RUN pip install --no-deps -e . \
    && mkdir -p /app/out /app/logs /app/data/raw/manual \
    && chown -R bondcore:bondcore /app/out /app/logs /app/data

USER bondcore
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1
CMD ["sh", "/app/docker/entrypoint.sh"]
