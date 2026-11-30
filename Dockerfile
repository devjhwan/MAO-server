# mao-server: the board. See README.md.
# Litestream, pinned (deploy/litestream.yml; used only with LITESTREAM_REPLICA_URL).
FROM litestream/litestream:0.3.13 AS litestream

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    MAO_HOST=0.0.0.0 \
    MAO_PORT=8000 \
    MAO_DB_PATH=/data/mao.db

WORKDIR /app

# The board's runtime dependencies (same bounds as pyproject.toml; a test checks).
RUN pip install "fastapi>=0.115" "uvicorn>=0.30" \
    && useradd --create-home --uid 1000 mao \
    && mkdir -p /data && chown mao:mao /data
COPY --from=litestream /usr/local/bin/litestream /usr/local/bin/litestream
COPY board ./board
COPY deploy ./deploy

# No USER: the container starts as root so deploy/entrypoint.sh can hand the
# data dir (a root-owned Render disk) to `mao`; it then runs everything as mao.
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status == 200 else 1)"

# deploy/entrypoint.sh (drops to mao): plain `python -m board`, or under Litestream when
# LITESTREAM_REPLICA_URL is set.
ENTRYPOINT ["/bin/sh", "/app/deploy/entrypoint.sh"]
