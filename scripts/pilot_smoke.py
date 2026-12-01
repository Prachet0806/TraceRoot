"""Isolated Docker Compose fixture, restart, backup and restore smoke test."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    project = "traceroot-smoke-" + uuid.uuid4().hex[:8]
    env = dict(os.environ)
    env["TRACEROOT_WEBHOOK_SECRET"] = secrets.token_urlsafe(32)
    env["TRACEROOT_OPERATOR_TOKEN"] = secrets.token_urlsafe(32)
    base = ["docker", "compose", "-p", project, "--env-file", ".env.example"]

    def run(*args: str) -> str:
        result = subprocess.run([*base, *args], cwd=ROOT, env=env, text=True,
                                encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            raise RuntimeError(f"docker compose {' '.join(args)}: {result.stderr[-1200:]}")
        return result.stdout.strip()

    def healthy() -> None:
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8080/healthz", timeout=2) as response:
                    if response.status == 200 and json.load(response)["status"] == "ok":
                        return
            except (OSError, ValueError):
                time.sleep(1)
        raise RuntimeError("API did not become healthy")

    try:
        run("up", "--build", "-d")
        healthy()
        run("exec", "-T", "traceroot", "python", "-m", "traceroot.cli",
            "ingest-fixture", "/app/fixtures/failed-attempt.json")
        def report(db: str | None = None) -> dict:
            args = ["exec", "-T", "traceroot", "python", "-m", "traceroot.cli"]
            if db:
                args.extend(["--db", db])
            args.extend(["report", "42", "9001", "1", "--format", "json"])
            return json.loads(run(*args))
        original = report()
        assert original["groups"] and original["groups"][0]["observations"][0]["citation"]
        run("restart", "traceroot")
        healthy()
        assert report()["diagnosis_id"] == original["diagnosis_id"]
        run("exec", "-T", "traceroot", "python", "scripts/pilot_snapshot.py",
            "/data/traceroot.sqlite3", "/data/smoke-backup.sqlite3")
        run("exec", "-T", "traceroot", "python", "scripts/pilot_snapshot.py",
            "/data/smoke-backup.sqlite3", "/data/smoke-restored.sqlite3")
        assert report("/data/smoke-restored.sqlite3")["diagnosis_id"] == original["diagnosis_id"]
        print(json.dumps({"status": "PASS", "health": "ok", "cited_report": True,
                          "restart": True, "restore": True}, sort_keys=True))
    finally:
        subprocess.run([*base, "down", "--volumes"], cwd=ROOT, env=env,
                       encoding="utf-8", errors="replace",
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"pilot smoke failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
