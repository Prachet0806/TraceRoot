"""Local fixture CLI for the first TraceRoot slice."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .core import (ConflictError, InputError, delete_evidence, get_report,
                   ingest_fixture, markdown_report)
from .github import GitHubClient, GitHubError
from .webhook import accept_webhook, work_once
from .server import serve_webhooks
from .comparison import decide_baseline
from .app_auth import (AppAuthenticationError, InstallationTokenProvider,
                       configured_token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="traceroot")
    parser.add_argument("--db", default="traceroot.sqlite3", help="SQLite path for local prototype")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest-fixture", help="Ingest a local JSON fixture, not a live GitHub run")
    ingest.add_argument("path", type=Path)
    collect = commands.add_parser("collect-github", help="Collect an attempt with a short-lived installation token")
    collect.add_argument("owner")
    collect.add_argument("repo")
    collect.add_argument("github_run_id", type=int)
    collect.add_argument("attempt_number", type=int)
    webhook = commands.add_parser("accept-webhook", help="Verify and queue a saved webhook body")
    webhook.add_argument("path", type=Path)
    webhook.add_argument("--signature", required=True)
    webhook.add_argument("--delivery-id", required=True)
    webhook.add_argument("--event", default="workflow_run")
    commands.add_parser("work-once", help="Process one durable queued attempt")
    commands.add_parser("work-loop", help="Process queued attempts until interrupted")
    server = commands.add_parser("serve-webhooks", help="Run a local webhook-only HTTP endpoint")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)
    baseline = commands.add_parser("compare-fixture", help="Evaluate a local baseline candidate fixture")
    baseline.add_argument("path", type=Path)
    deletion = commands.add_parser("delete-evidence", help="Delete local evidence and invalidate reports")
    deletion.add_argument("evidence_id")
    deletion.add_argument("--reason", choices=("RETENTION", "PRIVACY_REQUEST", "SECRET_EXPOSURE"),
                          default="PRIVACY_REQUEST")
    report = commands.add_parser("report", help="Read a deterministic report")
    report.add_argument("repository_id", type=int)
    report.add_argument("github_run_id", type=int)
    report.add_argument("attempt_number", type=int)
    report.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)
    try:
        if args.command == "ingest-fixture":
            fixture = json.loads(args.path.read_text(encoding="utf-8"))
            result = ingest_fixture(args.db, fixture)
            print(json.dumps({"diagnosis_id": result["diagnosis_id"],
                              "snapshot_hash": result["snapshot_hash"],
                              "groups": len(result["groups"])}, sort_keys=True))
        elif args.command == "collect-github":
            token = configured_token()
            fixture = GitHubClient(token).collect_attempt(
                args.owner, args.repo, args.github_run_id, args.attempt_number)
            result = ingest_fixture(args.db, fixture, authenticated_source=True)
            print(json.dumps({"diagnosis_id": result["diagnosis_id"],
                              "repository_id": result["repository_id"],
                              "github_run_id": result["github_run_id"],
                              "attempt_number": result["attempt_number"]}, sort_keys=True))
        elif args.command == "accept-webhook":
            result = accept_webhook(args.db, args.path.read_bytes(), args.signature,
                                    args.delivery_id, args.event,
                                    os.environ.get("TRACEROOT_WEBHOOK_SECRET", ""))
            print(json.dumps(result, sort_keys=True))
        elif args.command == "work-once":
            print(json.dumps(work_once(args.db, configured_token()),
                             sort_keys=True))
        elif args.command == "work-loop":
            provider = None if os.environ.get("TRACEROOT_GITHUB_TOKEN") else InstallationTokenProvider.from_environment()
            try:
                while True:
                    outcome = work_once(args.db, configured_token(provider))
                    if outcome["status"] != "IDLE":
                        print(json.dumps(outcome, sort_keys=True), flush=True)
                    time.sleep(5 if outcome["status"] == "IDLE" else 1)
            except KeyboardInterrupt:
                pass
        elif args.command == "serve-webhooks":
            if args.host not in ("127.0.0.1", "::1", "localhost"):
                raise InputError("Webhook server must bind to loopback behind a TLS proxy")
            serve_webhooks(args.db, os.environ.get("TRACEROOT_WEBHOOK_SECRET", ""),
                           args.host, args.port)
        elif args.command == "compare-fixture":
            payload = json.loads(args.path.read_text(encoding="utf-8"))
            result = decide_baseline(payload["failing"], payload["candidates"],
                                     payload.get("mechanism", "UNKNOWN_MECHANISM"))
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.command == "delete-evidence":
            count = delete_evidence(args.db, args.evidence_id, args.reason)
            print(json.dumps({"affected_snapshots": count, "evidence_id": args.evidence_id},
                             sort_keys=True))
        else:
            result = get_report(args.db, args.repository_id, args.github_run_id, args.attempt_number)
            if args.format == "json":
                print(json.dumps(result, indent=2, sort_keys=True))
            else:
                print(markdown_report(result), end="")
    except (OSError, json.JSONDecodeError, InputError, ConflictError, GitHubError,
            AppAuthenticationError) as exc:
        print(f"traceroot: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
