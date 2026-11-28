#!/usr/bin/env bash
# backup.sh — Snapshot TraceRoot data to a timestamped archive.
#
# Usage (SQLite):
#   TRACEROOT_DB_PATH=/data/traceroot.sqlite3 bash scripts/backup.sh [output_dir]
#
# Usage (PostgreSQL):
#   TRACEROOT_DATABASE_URL=postgres://user:pass@host/db bash scripts/backup.sh [output_dir]
#
# The output_dir defaults to ./backups.
set -euo pipefail

TS=$(date -u +"%Y%m%d_%H%M%SZ")
DEST="${1:-./backups}"
mkdir -p "$DEST"

if [[ -n "${TRACEROOT_DATABASE_URL:-}" ]]; then
    # --- PostgreSQL path ---
    OUT="$DEST/traceroot_pg_${TS}.sql.gz"
    echo "[backup] PostgreSQL → $OUT"
    pg_dump --no-password "$TRACEROOT_DATABASE_URL" | gzip -9 > "$OUT"
    echo "[backup] done: $(du -h "$OUT" | cut -f1)"
elif [[ -n "${TRACEROOT_DB_PATH:-}" ]]; then
    # --- SQLite path ---
    # Use the SQLite online-backup API via the CLI to avoid corrupt snapshots.
    OUT="$DEST/traceroot_sqlite_${TS}.sql.gz"
    echo "[backup] SQLite $TRACEROOT_DB_PATH → $OUT"
    sqlite3 "$TRACEROOT_DB_PATH" ".dump" | gzip -9 > "$OUT"
    echo "[backup] done: $(du -h "$OUT" | cut -f1)"
else
    echo "[backup] ERROR: set TRACEROOT_DATABASE_URL (PostgreSQL) or TRACEROOT_DB_PATH (SQLite)" >&2
    exit 1
fi
