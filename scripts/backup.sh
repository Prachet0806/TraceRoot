#!/usr/bin/env bash
# backup.sh — Snapshot TraceRoot data to a timestamped archive.
#
# Usage:
#   TRACEROOT_DB_PATH=/data/traceroot.sqlite3 bash scripts/backup.sh [output_dir]
#
# The output_dir defaults to ./backups.
#
# Retention lifecycle: set TRACEROOT_BACKUP_RETENTION_DAYS=N to delete this
# script's own archives (traceroot_*) in output_dir older than N days after a
# successful backup. Deleted evidence remains in older archives until they age
# out, so N is the documented upper bound for evidence deletion from backups.
# Without the sqlite3 CLI the SQLite path writes a consistent binary snapshot
# with scripts/pilot_snapshot.py instead of a SQL dump.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

TS=$(date -u +"%Y%m%d_%H%M%SZ")
DEST="${1:-./backups}"
mkdir -p "$DEST"

if [[ -n "${TRACEROOT_DB_PATH:-}" ]]; then
    # --- SQLite path ---
    # Use the SQLite online-backup API via the CLI to avoid corrupt snapshots.
    if command -v sqlite3 >/dev/null 2>&1; then
        OUT="$DEST/traceroot_sqlite_${TS}.sql.gz"
        echo "[backup] SQLite $TRACEROOT_DB_PATH → $OUT"
        sqlite3 "$TRACEROOT_DB_PATH" ".dump" | gzip -9 > "$OUT"
    else
        OUT="$DEST/traceroot_sqlite_${TS}.sqlite3"
        echo "[backup] SQLite (python snapshot) $TRACEROOT_DB_PATH → $OUT"
        "${PYTHON:-python3}" "$SCRIPT_DIR/pilot_snapshot.py" "$TRACEROOT_DB_PATH" "$OUT"
    fi
    echo "[backup] done: $(du -h "$OUT" | cut -f1)"
else
    echo "[backup] ERROR: set TRACEROOT_DB_PATH" >&2
    exit 1
fi

if [[ -n "${TRACEROOT_BACKUP_RETENTION_DAYS:-}" ]]; then
    if [[ ! "$TRACEROOT_BACKUP_RETENTION_DAYS" =~ ^[0-9]+$ ]]; then
        echo "[backup] ERROR: TRACEROOT_BACKUP_RETENTION_DAYS must be a whole number" >&2
        exit 1
    fi
    echo "[backup] pruning traceroot_* archives older than $TRACEROOT_BACKUP_RETENTION_DAYS days in $DEST"
    find "$DEST" -maxdepth 1 -type f -name 'traceroot_*' -mtime +"$TRACEROOT_BACKUP_RETENTION_DAYS" -print -delete
fi
