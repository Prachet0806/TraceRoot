# TraceRoot local pilot image. The Compose stack binds its port to host loopback.

FROM python:3.12-slim

WORKDIR /app

# Install the package after its source is present; fail the build on dependency errors.
COPY pyproject.toml ./
COPY traceroot/ ./traceroot/
COPY fixtures/ ./fixtures/
COPY scripts/pilot_snapshot.py scripts/alert_check.py scripts/phase2_record.py ./scripts/
COPY docs/phase2/expectations/ ./phase2/expectations/
RUN pip install --no-cache-dir .

# Non-root user for least privilege
RUN useradd -r -u 1000 -s /sbin/nologin traceroot && \
    mkdir -p /data && chown -R traceroot:traceroot /app /data
USER traceroot

VOLUME ["/data"]
ENV TRACEROOT_DB_PATH=/data/traceroot.sqlite3

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/healthz')" || exit 1

CMD ["python", "-m", "traceroot.cli", "serve-webhooks", "--host", "0.0.0.0", "--port", "8080"]
