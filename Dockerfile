# TraceRoot production image
# Build: docker build -t traceroot .
# Run:   docker run -e TRACEROOT_WEBHOOK_SECRET=... -p 8080:8080 traceroot

FROM python:3.12-slim AS base

WORKDIR /app

# Layer: system deps (rarely change)
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Layer: Python deps (change less often than source)
COPY pyproject.toml ./
# Install pinned extras for serve mode: cryptography (signing) + psycopg (optional PG)
RUN pip install --no-cache-dir -e ".[serve]" 2>/dev/null || pip install --no-cache-dir -e . && \
    pip install --no-cache-dir "psycopg[binary]>=3.1" || true

# Layer: application source
COPY traceroot/ ./traceroot/
COPY migrations/ ./migrations/
COPY fixtures/ ./fixtures/

# Non-root user for least privilege
RUN useradd -r -u 1000 -s /sbin/nologin traceroot && \
    chown -R traceroot:traceroot /app
USER traceroot

# SQLite data volume (ignored when TRACEROOT_DATABASE_URL points to PostgreSQL)
VOLUME ["/data"]
ENV TRACEROOT_DB_PATH=/data/traceroot.sqlite3

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/healthz')" || exit 1

CMD ["python", "-m", "traceroot", "serve-webhooks", "--host", "0.0.0.0", "--port", "8080"]
