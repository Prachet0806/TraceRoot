"""Evaluation protocol CLI: ``python -m traceroot.eval_cli COMMAND``.

Covers the steps around the existing ``eval-*`` commands in ``traceroot.cli``:
build freeze, plan-driven discovery, split assignment, two-reviewer merge,
composition and contamination checks, protocol freeze, holdout authorization,
blinded review, gate evaluation and development-only build comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .core import InputError
from .eval_corpus import discover, read_json, write_json
from .eval_protocol import (apply_review, assign_splits, authorize_holdout, check_contamination,
                            corpus_composition, evaluate_gates, export_review_sheet, freeze_build,
                            freeze_protocol, load_rule_sources, merge_reviews, verify_build)
from .github import GitHubClient, GitHubError

DEFAULT_RULE_SOURCES = Path(__file__).resolve().parent.parent / "fixtures" / "eval" / "rule_sources.json"


def _new_file(path: Path) -> Path:
    if path.exists() or not path.parent.is_dir():
        raise InputError(f"Output must be a new file in an existing directory: {path}")
    return path


def compare_builds(old: dict, new: dict, arm: str = "C") -> dict:
    """Paired per-family comparison of two scorecards on the same development corpus."""
    if old["corpus_sha256"] != new["corpus_sha256"] or old["split"] != new["split"]:
        raise InputError("Compare scorecards from the same frozen corpus and split")
    if new["split"] != "development":
        raise InputError("Build comparisons for rule changes use the development split only")
    before = {row["case_id"]: row for row in old["results"]}
    changes = {"gained": [], "lost": [], "new_abstention": [], "new_diagnosis_on_unresolved": [],
               "citation_regressions": []}
    for row in new["results"]:
        prior = before.get(row["case_id"])
        if prior is None:
            continue
        a, b = prior["arms"][arm][0], row["arms"][arm][0]
        if a["top1_correct"] is False and b["top1_correct"] is True:
            changes["gained"].append(row["case_id"])
        if a["top1_correct"] is True and b["top1_correct"] is False:
            changes["lost"].append(row["case_id"])
        if a["outcome"] == "DIAGNOSED" and b["outcome"] == "ABSTAINED":
            changes["new_abstention"].append(row["case_id"])
        if row["ground_truth"] == "unresolved" and a["outcome"] != "DIAGNOSED" and b["outcome"] == "DIAGNOSED":
            changes["new_diagnosis_on_unresolved"].append(row["case_id"])
        if b["invalid_citations"] > a["invalid_citations"]:
            changes["citation_regressions"].append(row["case_id"])
    accept = (not changes["lost"] and not changes["new_diagnosis_on_unresolved"]
              and not changes["citation_regressions"] and len(changes["gained"]) > 0)
    return {"arm": arm, "families_compared": sum(1 for r in new["results"] if r["case_id"] in before),
            "changes": changes, "summary": {key: len(value) for key, value in changes.items()},
            "recommendation": "ACCEPT" if accept else "REVIEW" if changes["gained"] else "REJECT"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m traceroot.eval_cli", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("freeze-build", help="Copy package sources into a hashed freeze directory")
    p.add_argument("destination", type=Path)
    p.add_argument("--label", required=True)

    p = sub.add_parser("verify-build", help="Verify a freeze directory")
    p.add_argument("destination", type=Path)

    p = sub.add_parser("plan-discover", help="Run eval discovery over a sampling plan's repositories")
    p.add_argument("plan", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--pages", type=int, default=3)
    p.add_argument("--created-after", metavar="ISO8601")
    p.add_argument("--languages", nargs="*", help="Subset of plan language groups")

    p = sub.add_parser("assign-splits", help="Assign repositories to development/held-out")
    p.add_argument("snapshot", type=Path)
    p.add_argument("labels", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--held-out-fraction", type=float, default=0.4)
    p.add_argument("--seed", required=True)
    p.add_argument("--rule-sources", type=Path, default=DEFAULT_RULE_SOURCES)
    p.add_argument("--held-out-after", metavar="ISO8601")

    p = sub.add_parser("merge-reviews", help="Merge two independent label files and list disagreements")
    p.add_argument("first", type=Path)
    p.add_argument("second", type=Path)
    p.add_argument("output", type=Path)

    p = sub.add_parser("composition", help="Report split composition and held-out minimums")
    p.add_argument("corpus", type=Path)

    p = sub.add_parser("contamination", help="Check held-out cases against rule sources and freeze time")
    p.add_argument("corpus", type=Path)
    p.add_argument("--rule-sources", type=Path, default=DEFAULT_RULE_SOURCES)
    p.add_argument("--rule-freeze-time", metavar="ISO8601")

    p = sub.add_parser("freeze-protocol", help="Freeze thresholds, corpus and build into a dated protocol")
    p.add_argument("corpus", type=Path)
    p.add_argument("build", type=Path, help="Freeze directory from freeze-build")
    p.add_argument("output", type=Path)
    p.add_argument("--model", help="Pinned arm-B model ID")
    p.add_argument("--notes", default="")

    p = sub.add_parser("open-holdout", help="Authorize the one-time held-out run and record it")
    p.add_argument("corpus", type=Path)
    p.add_argument("protocol", type=Path)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--new-cohort", action="store_true")

    p = sub.add_parser("review-export", help="Export a blinded review sheet and a private key")
    p.add_argument("scorecard", type=Path)
    p.add_argument("corpus", type=Path)
    p.add_argument("sheet", type=Path)
    p.add_argument("key", type=Path)

    p = sub.add_parser("review-apply", help="Apply blinded judgments and recompute reviewed metrics")
    p.add_argument("scorecard", type=Path)
    p.add_argument("sheet", type=Path)
    p.add_argument("key", type=Path)
    p.add_argument("output", type=Path)

    p = sub.add_parser("gates", help="Evaluate E0, P0, P1 and release gates for a scorecard")
    p.add_argument("scorecard", type=Path)
    p.add_argument("protocol", type=Path)
    p.add_argument("--contamination", type=Path, help="JSON output of the contamination command")
    p.add_argument("--live-proof", choices=("pass", "fail"))

    p = sub.add_parser("compare-builds", help="Paired development comparison of two scorecards")
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--arm", default="C")

    p = sub.add_parser("counterexamples", help="Run the causal-rule counterexample corpus and strong-gate check")

    p = sub.add_parser("pilot-packets", help="Build counterbalanced pilot study packets and a private key")
    p.add_argument("corpus", type=Path)
    p.add_argument("packets", type=Path)
    p.add_argument("key", type=Path)
    p.add_argument("--participants", nargs="+", required=True, metavar="CODE")
    p.add_argument("--max-cases", type=int, default=8)

    p = sub.add_parser("pilot-score", help="Score completed pilot packets against the key")
    p.add_argument("packets", type=Path)
    p.add_argument("key", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "freeze-build":
            result = freeze_build(args.destination, label=args.label)
            result = {key: result[key] for key in ("label", "frozen_at", "freeze_sha256", "git_head", "git_dirty")}
        elif args.command == "verify-build":
            result = verify_build(args.destination)
            result = {key: result[key] for key in ("label", "frozen_at", "freeze_sha256")}
        elif args.command == "plan-discover":
            plan = read_json(args.plan)
            groups = plan["repositories"]
            selected = args.languages or list(groups)
            repositories = [repo for group in selected for repo in groups[group]]
            client = GitHubClient(os.environ.get("TRACEROOT_GITHUB_TOKEN", ""), allow_anonymous=True)
            artifact = discover(client, repositories, per_repo=plan["per_repo"], pages=args.pages,
                                created_after=args.created_after or plan.get("held_out_after"))
            write_json(_new_file(args.output), artifact)
            result = {"output": str(args.output), "samples": len(artifact["samples"])}
        elif args.command == "assign-splits":
            registry = load_rule_sources(args.rule_sources)
            artifact = assign_splits(read_json(args.snapshot), read_json(args.labels),
                                     held_out_fraction=args.held_out_fraction, seed=args.seed,
                                     registry=registry, held_out_after=args.held_out_after)
            write_json(_new_file(args.output), artifact)
            splits = [label["split"] for label in artifact["labels"]]
            result = {"output": str(args.output), "development": splits.count("development"),
                      "held_out": splits.count("held_out")}
        elif args.command == "merge-reviews":
            artifact = merge_reviews(read_json(args.first), read_json(args.second))
            write_json(_new_file(args.output), artifact)
            result = {"output": str(args.output), **artifact["agreement"]}
        elif args.command == "composition":
            result = corpus_composition(read_json(args.corpus))
        elif args.command == "contamination":
            corpus = read_json(args.corpus)
            result = check_contamination(corpus, corpus["snapshot"], load_rule_sources(args.rule_sources),
                                         rule_freeze_time=args.rule_freeze_time)
        elif args.command == "freeze-protocol":
            build = verify_build(args.build)
            artifact = freeze_protocol(corpus=read_json(args.corpus), build_freeze_sha256=build["freeze_sha256"],
                                       model=args.model, notes=args.notes)
            write_json(_new_file(args.output), artifact)
            result = {"output": str(args.output), "protocol_sha256": artifact["protocol_sha256"]}
        elif args.command == "open-holdout":
            result = authorize_holdout(read_json(args.corpus), read_json(args.protocol), args.ledger,
                                       new_cohort=args.new_cohort)
        elif args.command == "review-export":
            sheet, key = export_review_sheet(read_json(args.scorecard), read_json(args.corpus))
            write_json(_new_file(args.sheet), sheet)
            write_json(_new_file(args.key), key)
            result = {"sheet": str(args.sheet), "key": str(args.key), "items": len(sheet["items"])}
        elif args.command == "review-apply":
            artifact = apply_review(read_json(args.scorecard), read_json(args.sheet), read_json(args.key))
            write_json(_new_file(args.output), artifact)
            result = {"output": str(args.output), "reviewed_paired": artifact["reviewed_paired"]}
        elif args.command == "gates":
            contamination = read_json(args.contamination) if args.contamination else None
            live = None if args.live_proof is None else args.live_proof == "pass"
            result = evaluate_gates(read_json(args.scorecard), read_json(args.protocol),
                                    contamination=contamination, live_proof_passed=live)
        elif args.command == "counterexamples":
            from .counterexamples import DEFAULT_CORPUS, DEFAULT_REVIEW, run_counterexamples, strong_gate_status
            run = run_counterexamples(read_json(DEFAULT_CORPUS))
            result = {**{k: v for k, v in run.items() if k != "results"},
                      "failing": [r for r in run["results"] if not r["passed"]],
                      "strong_gate": strong_gate_status(run, read_json(DEFAULT_REVIEW))}
        elif args.command == "pilot-packets":
            from .pilot_study import build_packets
            packets, key = build_packets(read_json(args.corpus), participants=args.participants,
                                         max_cases=args.max_cases)
            write_json(_new_file(args.packets), packets)
            write_json(_new_file(args.key), key)
            result = {"packets": str(args.packets), "key": str(args.key), "participants": len(packets["packets"])}
        elif args.command == "pilot-score":
            from .pilot_study import score_responses
            result = score_responses(read_json(args.packets), read_json(args.key))
        else:
            result = compare_builds(read_json(args.old), read_json(args.new), args.arm)
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, InputError, GitHubError) as exc:
        print(f"traceroot: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
