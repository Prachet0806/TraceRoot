"""CLI for TraceRoot operations, ingestion, comparison, and reporting."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections.abc import Callable
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from .app_auth import (AppAuthenticationError, InstallationTokenProvider,
                       configured_token)
from .benchmark import LLMLogTail, run_benchmark
from .comparison import decide_baseline, run_baseline_comparison
from .core import (ConflictError, InputError, _connect, delete_evidence, get_report,
                   grant_user_role, ingest_fixture, markdown_report,
                   register_repository, set_repository_policy)
from .diagnosis import publish_diagnosis_revision
from .faults import configured_client_factory
from .eval_corpus import SPLITS, CachedCollectionClient, collect, discover, freeze, label_template, read_json, write_json
from .evaluation import load_and_run_evaluation
from .github import GitHubClient, GitHubError
from .knowledge import OpenAIModelAdapter, create_issue, review_issue_mapping
from .server import create_user_token, serve_webhooks, vacuum_database
from .webhook import (DEFAULT_RECONCILE_MAX_PAGES, DEFAULT_RECONCILE_PER_PAGE, accept_webhook,
                      reconcile_repository, run_work_loop, work_once, workflow_allowed)


def _ancestry_lookup(db_path: str, repository_id: int) -> Callable[[str, str], dict] | None:
    """Commit-order lookup for run-comparison; without it no passing run can qualify."""
    with closing(_connect(db_path)) as conn:
        repo = conn.execute("""SELECT owner, name FROM repository
            WHERE github_repo_id=? AND installation_status='ACTIVE'""", (repository_id,)).fetchone()
    if repo is None or not (os.environ.get("TRACEROOT_GITHUB_TOKEN")
                            or os.environ.get("TRACEROOT_GITHUB_PRIVATE_KEY_PATH")):
        print("traceroot: commit order not checked, so no passing run can qualify; "
              "register the repository and configure GitHub credentials", file=sys.stderr)
        return None
    client = GitHubClient(configured_token())
    return lru_cache(maxsize=None)(lambda base, head: client.compare_commits(repo["owner"], repo["name"], base, head))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="traceroot")
    parser.add_argument("--db", default=os.environ.get("TRACEROOT_DB_PATH", "traceroot.sqlite3"),
                        help="SQLite path for local pilot (or TRACEROOT_DB_PATH)")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest-fixture", help="Ingest a local JSON fixture, not a live GitHub run")
    ingest.add_argument("path", type=Path)

    collect_cmd = commands.add_parser("collect-github", help="Collect an attempt with a short-lived installation token")
    collect_cmd.add_argument("owner")
    collect_cmd.add_argument("repo")
    collect_cmd.add_argument("github_run_id", type=int)
    collect_cmd.add_argument("attempt_number", type=int)

    reconcile = commands.add_parser("reconcile", help="Backfill missed completed runs from GitHub")
    reconcile.add_argument("owner")
    reconcile.add_argument("repo")
    reconcile.add_argument("--repository-id", type=int, default=None)
    reconcile.add_argument("--per-page", type=int, default=DEFAULT_RECONCILE_PER_PAGE)
    reconcile.add_argument("--max-pages", type=int, default=DEFAULT_RECONCILE_MAX_PAGES)

    webhook = commands.add_parser("accept-webhook", help="Verify and queue a saved webhook body")
    webhook.add_argument("path", type=Path)
    webhook.add_argument("--signature", required=True)
    webhook.add_argument("--delivery-id", required=True)
    webhook.add_argument("--event", default="workflow_run")

    commands.add_parser("work-once", help="Process one durable queued attempt")
    loop = commands.add_parser("work-loop", help="Process queued attempts until interrupted")
    loop.add_argument("--reconcile-interval", type=int,
                      default=int(os.environ.get("TRACEROOT_RECONCILE_INTERVAL_SECONDS", "0") or 0),
                      help="Seconds between reconciliation scans of active repositories (0 disables)")

    server = commands.add_parser("serve-webhooks", help="Run a local webhook and API HTTP endpoint")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)

    baseline = commands.add_parser("compare-fixture", help="Evaluate a local baseline candidate fixture")
    baseline.add_argument("path", type=Path)

    run_cmp = commands.add_parser("run-comparison", help="Run baseline comparison on stored attempts")
    run_cmp.add_argument("repository_id", type=int)
    run_cmp.add_argument("github_run_id", type=int)
    run_cmp.add_argument("attempt_number", type=int)
    run_cmp.add_argument("--mechanism", default="UNKNOWN_MECHANISM")

    pub_rev = commands.add_parser("publish-revision", help="Publish a new diagnosis revision")
    pub_rev.add_argument("repository_id", type=int)
    pub_rev.add_argument("github_run_id", type=int)
    pub_rev.add_argument("attempt_number", type=int)
    pub_rev.add_argument("--baseline-decision-id", default=None)

    reg_repo = commands.add_parser("register-repo", help="Register a repository for RBAC and policies")
    reg_repo.add_argument("github_repo_id", type=int)
    reg_repo.add_argument("owner")
    reg_repo.add_argument("name")
    reg_repo.add_argument("--installation-id", default=None)
    reg_repo.add_argument("--reactivate", action="store_true",
                          help="Resume a revoked repository; user roles must be granted or synced again")

    grant = commands.add_parser("grant-role", help="Grant a user role on a repository")
    grant.add_argument("github_user_id", type=int)
    grant.add_argument("repository_uuid")
    grant.add_argument("role", choices=("READER", "MAINTAINER", "TENANT_ADMIN"))

    tok = commands.add_parser("create-token", help="Generate an API bearer token for a GitHub user ID")
    tok.add_argument("github_user_id", type=int)

    pol = commands.add_parser("set-policy", help="Set repository retention and model opt-in policy")
    pol.add_argument("repository_uuid")
    pol.add_argument("--retention-days", type=int, default=None)
    pol.add_argument("--model-opt-in", choices=("true", "false"), default=None)

    issue_cmd = commands.add_parser("create-issue", help="Create a repository issue")
    issue_cmd.add_argument("repository_id", type=int)
    issue_cmd.add_argument("title")
    issue_cmd.add_argument("--group-id", default=None)

    rev_issue = commands.add_parser("review-issue", help="Review an issue-cluster mapping")
    rev_issue.add_argument("mapping_id")
    rev_issue.add_argument("state", choices=("CANDIDATE", "CONFIRMED", "REJECTED"))
    rev_issue.add_argument("reviewer_user_id", type=int)

    deletion = commands.add_parser("delete-evidence", help="Delete local evidence and invalidate reports")
    deletion.add_argument("evidence_id")
    deletion.add_argument("--reason", choices=("RETENTION", "PRIVACY_REQUEST", "SECRET_EXPOSURE"),
                          default="PRIVACY_REQUEST")
    deletion.add_argument("--no-vacuum", action="store_true",
                          help="Skip rewriting the SQLite file (deleted text may remain in free pages)")

    eval_cmd = commands.add_parser("run-eval", help="Run the original three-arm fixture smoke check")
    eval_cmd.add_argument("path", type=Path)

    sample = commands.add_parser("eval-discover", help="Create a sampling manifest from public repositories")
    sample.add_argument("output", type=Path)
    sample.add_argument("repositories", nargs="+", metavar="OWNER/REPO")
    sample.add_argument("--per-repo", type=int, default=20)
    sample.add_argument("--pages", type=int, default=3)
    sample.add_argument("--created-after", metavar="ISO8601",
                        help="Keep only failures that started at or after this time (held-out window)")

    snapshots = commands.add_parser("eval-collect", help="Collect attempt-specific evidence from a sampling manifest")
    snapshots.add_argument("manifest", type=Path)
    snapshots.add_argument("output", type=Path)
    snapshots.add_argument("--checkout-db", type=Path, help="Read verified checkout attestations from this local DB")
    snapshots.add_argument("--cache-dir", type=Path,
                           help="Cache redacted attempts here so an interrupted collection can resume")

    template = commands.add_parser("eval-label-template", help="Export labels for blinded corpus adjudication")
    template.add_argument("snapshot", type=Path)
    template.add_argument("output", type=Path)

    freeze_cmd = commands.add_parser("eval-freeze", help="Validate and checksum reviewed labels and evidence")
    freeze_cmd.add_argument("snapshot", type=Path)
    freeze_cmd.add_argument("labels", type=Path)
    freeze_cmd.add_argument("output", type=Path)

    benchmark = commands.add_parser("eval-benchmark", help="Run the four benchmark arms on a frozen split")
    benchmark.add_argument("corpus", type=Path)
    benchmark.add_argument("output", type=Path)
    benchmark.add_argument("--split", choices=SPLITS, default="development")
    benchmark.add_argument("--model", required=True, help="Pinned OpenAI Chat Completions model ID")
    benchmark.add_argument("--input-per-million", type=float, required=True, metavar="USD")
    benchmark.add_argument("--output-per-million", type=float, required=True, metavar="USD")
    benchmark.add_argument("--compute-per-hour", type=float, required=True, metavar="USD")
    benchmark.add_argument("--max-model-calls", type=int, required=True)
    benchmark.add_argument("--protocol", type=Path, help="Frozen protocol; required for the held-out split")
    benchmark.add_argument("--holdout-ledger", type=Path, help="Holdout ledger; required for the held-out split")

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
            if not workflow_allowed(fixture.get("workflow_id")):
                raise InputError("Workflow is not allowlisted")
            result = ingest_fixture(args.db, fixture, authenticated_source=True)
            print(json.dumps({"diagnosis_id": result["diagnosis_id"],
                              "repository_id": result["repository_id"],
                              "github_run_id": result["github_run_id"],
                              "attempt_number": result["attempt_number"]}, sort_keys=True))
        elif args.command == "reconcile":
            result = reconcile_repository(args.db, args.owner, args.repo, configured_token(),
                                          repository_id=args.repository_id,
                                          per_page=args.per_page, max_pages=args.max_pages)
            print(json.dumps(result, sort_keys=True))
        elif args.command == "accept-webhook":
            result = accept_webhook(args.db, args.path.read_bytes(), args.signature,
                                    args.delivery_id, args.event,
                                    os.environ.get("TRACEROOT_WEBHOOK_SECRET", ""))
            print(json.dumps(result, sort_keys=True))
        elif args.command == "work-once":
            print(json.dumps(work_once(args.db, configured_token()), sort_keys=True))
        elif args.command == "work-loop":
            if args.reconcile_interval < 0:
                raise InputError("--reconcile-interval must be zero or positive")
            provider = None if os.environ.get("TRACEROOT_GITHUB_TOKEN") else InstallationTokenProvider.from_environment()
            client_factory, fault = configured_client_factory()
            if fault:
                print(json.dumps({"status": "FAULT_INJECTION_ACTIVE", "fault": fault}), flush=True)
            try:
                run_work_loop(args.db, token_source=lambda: configured_token(provider),
                              client_factory=client_factory,
                              invalidate_token=provider.invalidate if provider else None,
                              installation_id=provider.installation_id if provider else None,
                              reconcile_interval=args.reconcile_interval,
                              emit=lambda event: print(json.dumps(event, sort_keys=True), flush=True))
            except KeyboardInterrupt:
                pass
        elif args.command == "serve-webhooks":
            if (args.host not in ("127.0.0.1", "::1", "localhost")
                    and not (args.host == "0.0.0.0"
                             and os.environ.get("TRACEROOT_ALLOW_CONTAINER_BIND") == "1")):
                raise InputError("Non-loopback bind requires TRACEROOT_ALLOW_CONTAINER_BIND=1")
            serve_webhooks(args.db, os.environ.get("TRACEROOT_WEBHOOK_SECRET", ""),
                           args.host, args.port)
        elif args.command == "compare-fixture":
            payload = json.loads(args.path.read_text(encoding="utf-8"))
            result = decide_baseline(payload["failing"], payload["candidates"],
                                     payload.get("mechanism", "UNKNOWN_MECHANISM"))
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.command == "run-comparison":
            result = run_baseline_comparison(args.db, args.repository_id, args.github_run_id,
                                             args.attempt_number, mechanism=args.mechanism,
                                             compare_fn=_ancestry_lookup(args.db, args.repository_id))
            print(json.dumps(result, indent=2, sort_keys=True))
        elif args.command == "publish-revision":
            result = publish_diagnosis_revision(args.db, args.repository_id, args.github_run_id,
                                                args.attempt_number,
                                                baseline_decision_id=args.baseline_decision_id)
            print(json.dumps({"diagnosis_id": result["diagnosis_id"],
                              "revision": result["revision"],
                              "disposition": result["disposition"]}, sort_keys=True))
        elif args.command == "register-repo":
            print(json.dumps(register_repository(args.db, args.github_repo_id, args.owner,
                                                 args.name, args.installation_id,
                                                 reactivate=args.reactivate), sort_keys=True))
        elif args.command == "grant-role":
            grant_user_role(args.db, args.github_user_id, args.repository_uuid, args.role)
            print(json.dumps({"status": "GRANTED"}, sort_keys=True))
        elif args.command == "create-token":
            raw_token = secrets.token_urlsafe(32)
            create_user_token(args.db, args.github_user_id, raw_token)
            print(json.dumps({"status": "CREATED", "token": raw_token}, sort_keys=True))
        elif args.command == "set-policy":
            opt_in = None if args.model_opt_in is None else (args.model_opt_in == "true")
            print(json.dumps(set_repository_policy(args.db, args.repository_uuid,
                                                   retention_days=args.retention_days,
                                                   model_opt_in=opt_in), sort_keys=True))
        elif args.command == "create-issue":
            print(json.dumps(create_issue(args.db, args.repository_id, args.title,
                                          group_id=args.group_id), sort_keys=True))
        elif args.command == "review-issue":
            print(json.dumps(review_issue_mapping(args.db, args.mapping_id, args.state,
                                                  args.reviewer_user_id), sort_keys=True))
        elif args.command == "delete-evidence":
            count = delete_evidence(args.db, args.evidence_id, args.reason)
            vacuumed = False if args.no_vacuum else vacuum_database(args.db)
            print(json.dumps({"affected_snapshots": count, "evidence_id": args.evidence_id,
                              "vacuumed": vacuumed}, sort_keys=True))
        elif args.command == "run-eval":
            print(json.dumps(load_and_run_evaluation(args.path), indent=2, sort_keys=True))
        elif args.command in {"eval-discover", "eval-collect", "eval-label-template", "eval-freeze", "eval-benchmark"}:
            if args.output.exists() or not args.output.parent.is_dir():
                raise InputError("Evaluation output must be a new file in an existing directory")
            if args.command in {"eval-discover", "eval-collect"}:
                client = GitHubClient(os.environ.get("TRACEROOT_GITHUB_TOKEN", ""), allow_anonymous=True)
                if args.command == "eval-discover":
                    artifact = discover(client, args.repositories, per_repo=args.per_repo, pages=args.pages,
                                        created_after=args.created_after)
                else:
                    source = CachedCollectionClient(client, args.cache_dir) if args.cache_dir else client
                    artifact = collect(source, read_json(args.manifest), checkout_db=args.checkout_db)
            elif args.command == "eval-label-template":
                artifact = label_template(read_json(args.snapshot))
            elif args.command == "eval-freeze":
                artifact = freeze(read_json(args.snapshot), read_json(args.labels))
            else:
                if args.split == "held_out":
                    if not args.protocol or not args.holdout_ledger:
                        raise InputError("The held-out split needs --protocol and --holdout-ledger")
                    from .eval_protocol import authorize_holdout
                    authorize_holdout(read_json(args.corpus), read_json(args.protocol), args.holdout_ledger)
                model = LLMLogTail(OpenAIModelAdapter(os.environ.get("TRACEROOT_MODEL_API_KEY", ""),
                                                      model=args.model),
                                   input_per_million=args.input_per_million,
                                   output_per_million=args.output_per_million)
                artifact = run_benchmark(read_json(args.corpus), args.split, model,
                                         compute_per_hour=args.compute_per_hour,
                                         max_model_calls=args.max_model_calls)
            write_json(args.output, artifact)
            print(json.dumps({"output": str(args.output)}, sort_keys=True))
        else:
            result = get_report(args.db, args.repository_id, args.github_run_id, args.attempt_number)
            if args.format == "json":
                print(json.dumps(result, indent=2, sort_keys=True))
            else:
                print(markdown_report(result), end="")
    except (OSError, UnicodeError, json.JSONDecodeError, InputError, ConflictError, GitHubError,
            AppAuthenticationError) as exc:
        print(f"traceroot: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
