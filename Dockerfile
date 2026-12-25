# Fashion shop assistant: FastAPI + Whisper + ChromaDB. Build: docker build -t fashion-shop .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_ENV=production \
    HF_HOME=/app/data/.cache/huggingface \
    FASTEMBED_CACHE_PATH=/app/data/.cache/fastembed

WORKDIR /app
# curl is used by the container HEALTHCHECK. (ffmpeg was only needed for Whisper
# voice decoding, which is disabled on the free tier.)
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend
COPY migrations ./migrations
COPY scripts ./scripts
COPY alembic.ini ./
COPY data/products.csv data/shop_faq.txt ./data/

# Run as an unprivileged user; only data/ is writable.
RUN useradd --create-home --uid 10001 shop \
    && mkdir -p /app/data/vector_store /app/data/.cache \
    && chown -R shop:shop /app/data
USER shop

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/ready || exit 1

# --proxy-headers: behind the host's HTTPS proxy, see the real client IP (rate limits)
# and scheme (secure cookies, HSTS). One worker: background jobs and the search index
# run in-process; scale with more containers, not workers.
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --no-server-header"]
