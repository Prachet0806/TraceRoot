#!/usr/bin/env python3
"""alert_check.py — Lightweight health probe for TraceRoot; outputs Prometheus-compatible JSON.

Usage:
    python scripts/alert_check.py [--url http://localhost:8080] [--lag-minutes 15] [--db-path PATH]

The optional authenticated API probe reads a user bearer token (created with
``traceroot create-token``) from TRACEROOT_ALERT_API_TOKEN; it is never taken
from the command line. Exits 0 if healthy, 1 if any alert fires.
"""
from __future__ import annotations

import argparse
import json
import os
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
    """Counts overdue PENDING items and expired IN_PROGRESS leases (SQLite only).

    work_item has no creation time: a PENDING item is stale when its not_before
    is more than lag_minutes in the past, and an IN_PROGRESS item is stuck when
    its lease expired more than lag_minutes ago without being reclaimed.
    """
    if not db_path:
        return {"skip": True, "reason": "no TRACEROOT_DB_PATH"}
    p = Path(db_path)
    if not p.exists():
        return {"skip": True, "reason": "db file not found"}
    threshold = int(time.time()) - lag_minutes * 60
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            stale = conn.execute(
                "SELECT COUNT(*) FROM work_item WHERE status='PENDING' AND not_before < ?",
                (threshold,),
            ).fetchone()[0]
            stuck = conn.execute(
                "SELECT COUNT(*) FROM work_item WHERE status='IN_PROGRESS' AND lease_until < ?",
                (threshold,),
            ).fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM work_item WHERE status='PENDING'").fetchone()[0]
            failed = conn.execute(
                "SELECT COUNT(*) FROM work_item WHERE status='FAILED'").fetchone()[0]
            revoked = conn.execute(
                "SELECT COUNT(*) FROM repository WHERE installation_status!='ACTIVE'").fetchone()[0]
        finally:
            conn.close()
        return {"stale_items": stale, "stuck_leases": stuck, "pending_total": pending,
                "failed_total": failed, "revoked_repositories": revoked,
                "lag_minutes": lag_minutes, "ok": stale == 0 and stuck == 0}
    except sqlite3.Error as exc:
        return {"ok": False, "error": type(exc).__name__}


def _check_api_repositories(base_url: str, token: str) -> dict[str, Any]:
    if not token:
        return {"skip": True, "reason": "no TRACEROOT_ALERT_API_TOKEN"}
    req = urllib.request.Request(
        f"{base_url}/api/v1/repositories",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read(32768))
            return {"ok": resp.status == 200, "repository_count": len(body.get("items", []))}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def main() -> None:
    ap = argparse.ArgumentParser(description="TraceRoot health alert check")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--lag-minutes", type=int, default=DEFAULT_LAG_MINUTES)
    ap.add_argument("--db-path", default="")
    args = ap.parse_args()

    db_path = args.db_path or os.environ.get("TRACEROOT_DB_PATH", "")
    api_token = os.environ.get("TRACEROOT_ALERT_API_TOKEN", "")

    checks = {
        "healthz": _check_healthz(args.url),
        "queue_lag": _check_queue_lag(db_path, args.lag_minutes),
        "api_repositories": _check_api_repositories(args.url, api_token),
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
