#!/usr/bin/env python3
"""alert_check.py — Lightweight health probe for TraceRoot; outputs Prometheus-compatible JSON.

Usage:
    python scripts/alert_check.py [--url http://localhost:8080] [--lag-minutes 15] [--operator-token TOKEN]

Exits 0 if healthy, 1 if any alert fires.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_URL = "http://localhost:8080"
DEFAULT_LAG_MINUTES = 15


def _check_healthz(base_url: str) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(f"{base_url}/healthz", timeout=5) as resp:
            body = json.loads(resp.read(4096))
            return {"ok": resp.status == 200, "body": body}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _check_queue_lag(db_path: str | None, lag_minutes: int) -> dict[str, Any]:
    """Counts PENDING/IN_PROGRESS items older than lag_minutes (SQLite only)."""
    if not db_path:
        return {"skip": True, "reason": "no TRACEROOT_DB_PATH"}
    p = Path(db_path)
    if not p.exists():
        return {"skip": True, "reason": "db file not found"}
    threshold = int(time.time()) - lag_minutes * 60
    try:
        with sqlite3.connect(str(p), timeout=5) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM work_item WHERE status IN ('PENDING','IN_PROGRESS') AND created_at < ?",
                (threshold,),
            ).fetchone()[0]
        return {"stale_items": count, "lag_minutes": lag_minutes, "ok": count == 0}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _check_api_repositories(base_url: str, token: str) -> dict[str, Any]:
    if not token:
        return {"skip": True, "reason": "no operator token"}
    req = urllib.request.Request(
        f"{base_url}/api/v1/repositories",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read(32768))
            return {"ok": resp.status == 200, "repository_count": len(body.get("items", []))}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def main() -> None:
    ap = argparse.ArgumentParser(description="TraceRoot health alert check")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--lag-minutes", type=int, default=DEFAULT_LAG_MINUTES)
    ap.add_argument("--operator-token", default="")
    ap.add_argument("--db-path", default="")
    args = ap.parse_args()

    import os
    db_path = args.db_path or os.environ.get("TRACEROOT_DB_PATH", "")
    op_token = args.operator_token or os.environ.get("TRACEROOT_OPERATOR_TOKEN", "")

    checks = {
        "healthz": _check_healthz(args.url),
        "queue_lag": _check_queue_lag(db_path, args.lag_minutes),
        "api_repositories": _check_api_repositories(args.url, op_token),
    }

    alerts: list[str] = []
    for name, result in checks.items():
        if result.get("skip"):
            continue
        if not result.get("ok", True):
            alerts.append(name)

    output = {
        "timestamp": int(time.time()),
        "url": args.url,
        "healthy": len(alerts) == 0,
        "alerts": alerts,
        "checks": checks,
    }
    print(json.dumps(output, indent=2))
    sys.exit(0 if len(alerts) == 0 else 1)


if __name__ == "__main__":
    main()
