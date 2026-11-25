FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MAO_HOST=0.0.0.0 \
    MAO_PORT=8000 \
    MAO_DB_PATH=/data/mao.db

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY mao_mcp ./mao_mcp
RUN pip install . \
    && useradd --create-home --uid 1000 mao \
    && mkdir -p /data && chown mao:mao /data

USER mao
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status == 200 else 1)"

CMD ["python", "-m", "app"]
