#!/usr/bin/env bash
# restore.sh — Restore a TraceRoot backup archive.
#
# Usage (SQLite):
#   TRACEROOT_DB_PATH=/data/traceroot.sqlite3 bash scripts/restore.sh backup.sql.gz --confirm
#
# Usage (PostgreSQL):
#   TRACEROOT_DATABASE_URL=postgres://... bash scripts/restore.sh backup.sql.gz --confirm
#
# --confirm is REQUIRED to prevent accidental overwrites.
set -euo pipefail

ARCHIVE="${1:-}"
CONFIRM="${2:-}"

if [[ -z "$ARCHIVE" || ! -f "$ARCHIVE" ]]; then
    echo "[restore] ERROR: provide a valid backup file as the first argument" >&2
    exit 1
fi
if [[ "$CONFIRM" != "--confirm" ]]; then
    echo "[restore] ERROR: pass --confirm as the second argument to acknowledge data loss risk" >&2
    exit 1
fi

if [[ -n "${TRACEROOT_DATABASE_URL:-}" ]]; then
    echo "[restore] PostgreSQL ← $ARCHIVE"
    # Drop and recreate the target DB, then restore.
    # Requires superuser or appropriate privileges.
    DB_NAME=$(python3 -c "import urllib.parse,sys; u=urllib.parse.urlparse(sys.argv[1]); print(u.path.lstrip('/'))" "$TRACEROOT_DATABASE_URL")
    psql --no-password "$TRACEROOT_DATABASE_URL" -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$DB_NAME' AND pid<>pg_backend_pid();" || true
    gunzip -c "$ARCHIVE" | psql --no-password "$TRACEROOT_DATABASE_URL"
    echo "[restore] done"
elif [[ -n "${TRACEROOT_DB_PATH:-}" ]]; then
    echo "[restore] SQLite $TRACEROOT_DB_PATH ← $ARCHIVE"
    BAK="${TRACEROOT_DB_PATH}.bak.$(date -u +%Y%m%d_%H%M%SZ)"
    [[ -f "$TRACEROOT_DB_PATH" ]] && mv "$TRACEROOT_DB_PATH" "$BAK" && echo "[restore] old DB moved to $BAK"
    gunzip -c "$ARCHIVE" | sqlite3 "$TRACEROOT_DB_PATH"
    echo "[restore] done"
else
    echo "[restore] ERROR: set TRACEROOT_DATABASE_URL or TRACEROOT_DB_PATH" >&2
    exit 1
fi
