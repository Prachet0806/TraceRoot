#!/usr/bin/env bash
# restore.sh — Restore a TraceRoot backup archive.
#
# Usage:
#   TRACEROOT_DB_PATH=/data/traceroot.sqlite3 bash scripts/restore.sh backup.sql.gz --confirm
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

if [[ -z "${TRACEROOT_DB_PATH:-}" ]]; then
    echo "[restore] ERROR: set TRACEROOT_DB_PATH" >&2
    exit 1
fi

echo "[restore] SQLite $TRACEROOT_DB_PATH ← $ARCHIVE"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Build and check the restored copy first; the live database is untouched until it is good.
NEW="${TRACEROOT_DB_PATH}.restore.$$"
trap 'rm -f "$NEW"' EXIT
if [[ "$ARCHIVE" == *.sqlite3 ]]; then
    # Binary snapshot written by backup.sh without the sqlite3 CLI (checks integrity itself).
    "${PYTHON:-python3}" "$SCRIPT_DIR/pilot_snapshot.py" "$ARCHIVE" "$NEW"
else
    gunzip -t "$ARCHIVE"
    gunzip -c "$ARCHIVE" | sqlite3 -bail "$NEW"
fi
"${PYTHON:-python3}" - "$NEW" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
    sys.exit("[restore] ERROR: restored copy is corrupt")
try:
    conn.execute("SELECT version FROM schema_meta").fetchone()[0]
except (sqlite3.Error, TypeError):
    sys.exit("[restore] ERROR: archive does not contain a TraceRoot database")
conn.close()
PY
if [[ -f "$TRACEROOT_DB_PATH" ]]; then
    BAK="${TRACEROOT_DB_PATH}.bak.$(date -u +%Y%m%d_%H%M%SZ)"
    mv "$TRACEROOT_DB_PATH" "$BAK" && echo "[restore] old DB moved to $BAK"
fi
mv "$NEW" "$TRACEROOT_DB_PATH"
echo "[restore] done"
