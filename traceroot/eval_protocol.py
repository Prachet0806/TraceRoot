"""Evaluation protocol controls: build freezes, rule provenance, splits, review and gates.

These helpers enforce the E0 protocol in ``docs/07-evaluation.md`` without network or
model calls. They operate on the JSON artifacts produced by ``eval_corpus`` and
``benchmark`` and never modify a frozen corpus in place.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from typing import Any

from .core import InputError
from .eval_corpus import CATEGORIES, GROUND_TRUTH, SPLITS, _cases, benchmark_inputs, digest, valid_span, log_lines

PROTOCOL_SCHEMA = 1
REVIEW_SCHEMA = 1
REPO_ROOT = Path(__file__).resolve().parent.parent

# Minimum held-out composition from docs/07-evaluation.md.
HELD_OUT_MINIMUMS = {"families": 60, "baseline_eligible_adjudicated": 30, "unresolved": 15}

# Default release thresholds from docs/07-evaluation.md (Gates table).
DEFAULT_THRESHOLDS = {
    "p1_c_minus_d_min_pp": 5.0,
    "release_c_minus_a_min_pp": 5.0,
    "release_c_minus_b_min_pp": 5.0,
    "min_evidence_support": 0.95,
    "min_correct_abstention": 0.80,
    "min_adjudicated_coverage": 0.70,
    "max_false_confidence": 0.05,
    "min_cost_reduction_vs_b": 0.20,
    "max_p95_seconds": 30.0,
}

LABEL_COMPARE_FIELDS = ("category", "ground_truth", "failed_job_id", "failed_step_number",
                        "baseline_eligible", "expected_baseline_job_id")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_sha(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


# ---------------------------------------------------------------------------
# Build freeze (compatible with scripts/evidence_ablation_replay.py)
# ---------------------------------------------------------------------------

def freeze_build(destination: Path, *, label: str, source_root: Path = REPO_ROOT) -> dict:
    """Copy the package sources into ``destination`` with a hash manifest.

    The manifest records the git HEAD and whether the working tree had uncommitted
    changes, so a freeze taken before committing is still identifiable.
    """
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise InputError(f"Freeze destination is not empty: {destination}")
    package = source_root / "traceroot"
    sources = sorted(package.glob("*.py"))
    if not sources:
        raise InputError("No package sources to freeze")
    (destination / "traceroot").mkdir(parents=True)
    files = {}
    for path in sources:
        target = destination / "traceroot" / path.name
        shutil.copy2(path, target)
        files[f"traceroot/{path.name}"] = _sha256_file(target)
    from . import direct_diagnosis, failure_reasoning, log_parser
    manifest = {
        "label": label, "frozen_at": _now_iso(), "files": files,
        "git_head": _git("rev-parse", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain")),
        "versions": {"parser": log_parser.PARSER_VERSION, "direct_rules": direct_diagnosis.RULE_VERSION,
                     "step_evidence": failure_reasoning.VERSION},
    }
    manifest["freeze_sha256"] = _canonical_sha(manifest)
    (destination / "freeze.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                                             encoding="utf-8")
    return manifest


def verify_build(root: Path) -> dict:
    manifest = json.loads((root / "freeze.json").read_text(encoding="utf-8"))
    expected = manifest.pop("freeze_sha256")
    if _canonical_sha(manifest) != expected:
        raise InputError("Frozen manifest hash mismatch")
    for name, checksum in manifest["files"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or _sha256_file(path) != checksum:
            raise InputError(f"Frozen input mismatch for {name}")
    return {**manifest, "freeze_sha256": expected}


# ---------------------------------------------------------------------------
# Rule provenance and contamination
# ---------------------------------------------------------------------------

def load_rule_sources(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("rules"), list):
        raise InputError("Unsupported rule-source registry")
    return data


def contaminated_repositories(registry: dict) -> set[str]:
    """Repositories whose runs informed a rule; they may never enter the held-out split."""
    repos = set()
    for rule in registry["rules"]:
        for source in rule.get("sources", []):
            if source.get("repository"):
                repos.add(source["repository"].casefold())
    return repos


def unrecorded_rules(registry: dict) -> list[str]:
    return sorted(rule["rule_id"] for rule in registry["rules"]
                  if rule.get("provenance") == "PRE_FREEZE_UNRECORDED")


def check_contamination(corpus_or_labels: dict, snapshot: dict, registry: dict, *,
                        rule_freeze_time: str | None) -> dict:
    """Report held-out cases from rule-source repositories or from before the rule freeze."""
    cases = _cases(snapshot)
    labels = corpus_or_labels["labels"]
    items = labels.values() if isinstance(labels, dict) else labels
    blocked = contaminated_repositories(registry)
    violations, before_freeze = [], []
    for label in items:
        if label.get("split") != "held_out":
            continue
        case = cases[label["case_id"]]
        if case["source"]["repository"].casefold() in blocked:
            violations.append(label["case_id"])
        started = case["failing_attempt"].get("run_started_at") or case["failing_attempt"].get("created_at")
        if rule_freeze_time and (not started or started < rule_freeze_time):
            before_freeze.append(label["case_id"])
    unrecorded = unrecorded_rules(registry)
    status = ("FAIL" if violations or before_freeze
              else "UNVERIFIED" if unrecorded and not rule_freeze_time else "PASS")
    return {"status": status, "held_out_from_rule_sources": violations,
            "held_out_before_rule_freeze": before_freeze, "rules_without_recorded_sources": unrecorded,
            "rule_freeze_time": rule_freeze_time}


# ---------------------------------------------------------------------------
# Split assignment and minimums
# ---------------------------------------------------------------------------

def assign_splits(snapshot: dict, labels: dict, *, held_out_fraction: float, seed: str,
                  registry: dict | None = None, held_out_after: str | None = None) -> dict:
    """Assign whole repositories to splits deterministically.

    Rule-source repositories are forced into development. With ``held_out_after``,
    a repository is held-out-eligible only if every captured failure started after
    that time, so no held-out run can have been seen while rules were written.
    """
    if not 0 < held_out_fraction < 1:
        raise InputError("held_out_fraction must be between 0 and 1")
    cases = _cases(snapshot)
    blocked = contaminated_repositories(registry) if registry else set()
    by_repo: dict[str, list[dict]] = {}
    for label in labels["labels"]:
        repo = cases[label["case_id"]]["source"]["repository"].casefold()
        by_repo.setdefault(repo, []).append(label)
    eligible = []
    for repo, items in by_repo.items():
        if repo in blocked:
            continue
        if held_out_after:
            starts = [cases[item["case_id"]]["failing_attempt"].get("run_started_at") for item in items]
            if not all(start and start >= held_out_after for start in starts):
                continue
        eligible.append(repo)
    ranked = sorted(eligible, key=lambda repo: hashlib.sha256(f"{seed}:{repo}".encode()).hexdigest())
    total = sum(len(items) for items in by_repo.values())
    held, count = set(), 0
    for repo in ranked:
        if count >= held_out_fraction * total:
            break
        held.add(repo)
        count += len(by_repo[repo])
    updated = json.loads(json.dumps(labels))
    for label in updated["labels"]:
        repo = cases[label["case_id"]]["source"]["repository"].casefold()
        label["split"] = "held_out" if repo in held else "development"
    return updated


def corpus_composition(corpus: dict) -> dict:
    """Count representative families per split and check the held-out minimums."""
    out = {}
    for split in SPLITS:
        reps = [label for label in corpus["labels"].values()
                if label["split"] == split and label["representative"]]
        out[split] = {
            "families": len(reps),
            "baseline_eligible_adjudicated": sum(1 for l in reps if l["baseline_eligible"]
                                                 and l["ground_truth"] != "unresolved"),
            "unresolved": sum(1 for l in reps if l["ground_truth"] == "unresolved"),
            "by_category": {c: sum(1 for l in reps if l["category"] == c) for c in CATEGORIES},
            "repositories": len({_cases(corpus["snapshot"])[l["case_id"]]["source"]["repository"]
                                 for l in reps}),
        }
    held = out["held_out"]
    shortfall = {key: minimum - held[key] for key, minimum in HELD_OUT_MINIMUMS.items()
                 if held[key] < minimum}
    return {**out, "held_out_minimums": HELD_OUT_MINIMUMS, "held_out_shortfall": shortfall,
            "held_out_ready": not shortfall}


# ---------------------------------------------------------------------------
# Two-reviewer labelling
# ---------------------------------------------------------------------------

def _causes(label: dict) -> set[str]:
    return {" ".join(cause.casefold().split()) for cause in label.get("accepted_causes", [])}


def merge_reviews(first: dict, second: dict) -> dict:
    """Merge two independent label files; disagreements become disputed and need adjudication."""
    if first.get("snapshot_sha256") != second.get("snapshot_sha256"):
        raise InputError("Both reviews must label the same evidence snapshot")
    a = {label["case_id"]: label for label in first["labels"]}
    b = {label["case_id"]: label for label in second["labels"]}
    if set(a) != set(b):
        raise InputError("Both reviews must cover the same cases")
    merged, disagreements = [], []
    category_pairs = []
    for case_id in sorted(a):
        left, right = a[case_id], b[case_id]
        if not left.get("reviewers") or not right.get("reviewers"):
            raise InputError(f"Each review must name its reviewer for {case_id}")
        fields = [field for field in LABEL_COMPARE_FIELDS if left.get(field) != right.get(field)]
        if _causes(left) != _causes(right) and not (_causes(left) & _causes(right)):
            fields.append("accepted_causes")
        category_pairs.append((left.get("category"), right.get("category")))
        label = json.loads(json.dumps(left))
        label["reviewers"] = sorted({*left["reviewers"], *right["reviewers"]})
        label["accepted_causes"] = sorted({*left.get("accepted_causes", []), *right.get("accepted_causes", [])})
        label["confounds"] = sorted({*left.get("confounds", []), *right.get("confounds", [])})
        label["missing_evidence"] = sorted({*left.get("missing_evidence", []),
                                            *right.get("missing_evidence", [])})
        if fields:
            label["disputed"] = True
            label["adjudication"] = None
            label["review_disagreement"] = {
                field: {"first": left.get(field), "second": right.get(field)} for field in fields}
            disagreements.append({"case_id": case_id, "fields": fields})
        else:
            label["disputed"] = False
            label["adjudication"] = label.get("adjudication") or right.get("adjudication")
        merged.append(label)
    return {"schema_version": first["schema_version"], "snapshot_sha256": first["snapshot_sha256"],
            "labels": merged, "agreement": {"cases": len(a), "disagreements": len(disagreements),
                                            "category_kappa": cohen_kappa(category_pairs)},
            "disagreements": disagreements}


def cohen_kappa(pairs: list[tuple[Any, Any]]) -> float | None:
    if not pairs:
        return None
    observed = mean(x == y for x, y in pairs)
    values = {v for pair in pairs for v in pair}
    expected = sum((sum(x == v for x, _ in pairs) / len(pairs)) * (sum(y == v for _, y in pairs) / len(pairs))
                   for v in values)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


# ---------------------------------------------------------------------------
# Protocol freeze and holdout ledger
# ---------------------------------------------------------------------------

def freeze_protocol(*, corpus: dict, build_freeze_sha256: str, model: str | None,
                    thresholds: dict | None = None, notes: str = "") -> dict:
    values = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    unknown = set(values) - set(DEFAULT_THRESHOLDS)
    if unknown:
        raise InputError(f"Unknown thresholds: {sorted(unknown)}")
    protocol = {
        "schema_version": PROTOCOL_SCHEMA, "frozen_at": _now_iso(),
        "corpus_sha256": corpus["corpus_sha256"], "build_freeze_sha256": build_freeze_sha256,
        "arm_b_model": model, "thresholds": values, "held_out_minimums": HELD_OUT_MINIMUMS,
        "notes": notes,
    }
    protocol["protocol_sha256"] = _canonical_sha(protocol)
    return protocol


def verify_protocol(protocol: dict) -> None:
    body = {key: value for key, value in protocol.items() if key != "protocol_sha256"}
    if protocol.get("schema_version") != PROTOCOL_SCHEMA or _canonical_sha(body) != protocol.get("protocol_sha256"):
        raise InputError("Protocol checksum mismatch")


def authorize_holdout(corpus: dict, protocol: dict, ledger_path: Path, *, new_cohort: bool = False) -> dict:
    """Allow one held-out opening per frozen corpus and protocol, and record it."""
    verify_protocol(protocol)
    if protocol["corpus_sha256"] != corpus["corpus_sha256"]:
        raise InputError("Protocol was frozen for a different corpus")
    composition = corpus_composition(corpus)
    if not composition["held_out_ready"]:
        raise InputError(f"Held-out minimums not met: {composition['held_out_shortfall']}")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"openings": []}
    previous = [entry for entry in ledger["openings"] if entry["corpus_sha256"] == corpus["corpus_sha256"]]
    if previous and not new_cohort:
        raise InputError("This held-out cohort was already opened; tuning on it requires a fresh cohort")
    entry = {"corpus_sha256": corpus["corpus_sha256"], "protocol_sha256": protocol["protocol_sha256"],
             "opened_at": _now_iso()}
    ledger["openings"].append(entry)
    ledger_path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    return entry


# ---------------------------------------------------------------------------
# Blinded semantic and citation review
# ---------------------------------------------------------------------------

def export_review_sheet(scorecard: dict, corpus: dict, *, seed: int = 20261210) -> tuple[dict, dict]:
    """Produce a blinded sheet for reviewers and a private key mapping items to arms."""
    cases = {case["case_id"]: case for case, _ in benchmark_inputs(corpus, scorecard["split"])}
    rng = random.Random(seed)
    items, key = [], {}
    for row in scorecard["results"]:
        case = cases[row["case_id"]]
        logs = log_lines(case)
        for arm, trials in row["arms"].items():
            for trial_index, trial in enumerate(trials):
                for claim_index, claim in enumerate(trial["claims"] or [{}]):
                    if not claim and trial["cause"] is None:
                        continue
                    item_id = hashlib.sha256(
                        f"{seed}:{row['case_id']}:{arm}:{trial_index}:{claim_index}".encode()).hexdigest()[:16]
                    excerpts = []
                    for citation in claim.get("citations", []):
                        lines = logs.get(citation.get("job_id"), [])
                        if valid_span(logs, citation):
                            excerpts.append({"job_id": citation["job_id"], "line_start": citation["line_start"],
                                             "line_end": citation["line_end"],
                                             "text": lines[citation["line_start"] - 1:citation["line_end"]][:40]})
                        else:
                            excerpts.append({**citation, "text": None})
                    items.append({"item_id": item_id, "case_id": row["case_id"],
                                  "is_top_cause": claim_index == 0,
                                  "cause": trial["cause"] if claim_index == 0 else None,
                                  "claim_text": claim.get("text"), "claim_type": claim.get("kind"),
                                  "strength": claim.get("strength"), "citations": excerpts,
                                  "semantic_correct": None, "claim_supported": None, "reviewer": None,
                                  "notes": ""})
                    key[item_id] = {"arm": arm, "trial": trial_index, "claim": claim_index}
    rng.shuffle(items)
    sheet = {"schema_version": REVIEW_SCHEMA, "scorecard_sha256": digest(scorecard),
             "instructions": ("Judge each item without knowing which system produced it. semantic_correct: does "
                              "the cause match the adjudicated label (true/false/null if not a top cause)? "
                              "claim_supported: do the cited lines substantively support the claim text?"),
             "items": items}
    return sheet, {"schema_version": REVIEW_SCHEMA, "scorecard_sha256": digest(scorecard), "key": key}


def apply_review(scorecard: dict, sheet: dict, key: dict) -> dict:
    """Fold blinded judgments back into the scorecard and recompute reviewed metrics."""
    if sheet.get("scorecard_sha256") != digest(scorecard) or key.get("scorecard_sha256") != digest(scorecard):
        raise InputError("Review sheet and key must refer to this scorecard")
    reviewed = json.loads(json.dumps(scorecard))
    rows = {row["case_id"]: row for row in reviewed["results"]}
    for item in sheet["items"]:
        mapping = key["key"].get(item["item_id"])
        if mapping is None:
            raise InputError(f"Unknown review item {item['item_id']}")
        trial = rows[item["case_id"]]["arms"][mapping["arm"]][mapping["trial"]]
        if item["is_top_cause"] and item["semantic_correct"] is not None:
            trial["semantic_correct"] = bool(item["semantic_correct"])
        if trial["claims"] and item["claim_supported"] is not None:
            trial["claims"][mapping["claim"]]["reviewer_supported"] = bool(item["claim_supported"])
    reviewed["reviewed_metrics"] = {arm: reviewed_summary(reviewed["results"], arm)
                                    for arm in sorted({a for row in reviewed["results"] for a in row["arms"]})}
    eligible = [row for row in reviewed["results"] if row.get("baseline_eligible")]
    reviewed["reviewed_eligible_metrics"] = {arm: reviewed_summary(eligible, arm)
                                             for arm in reviewed["reviewed_metrics"]}
    reviewed["reviewed_paired"] = {
        "C_vs_A": reviewed_paired(reviewed["results"], "A"),
        "C_vs_B": reviewed_paired(reviewed["results"], "B"),
        "C_vs_D_eligible": reviewed_paired(eligible, "D"),
    }
    reviewed["release_review"] = "SEMANTIC_REVIEW_APPLIED"
    return reviewed


def _semantic(trial: dict) -> bool | None:
    if trial.get("top1_correct") is None:
        return None
    if trial["cause"] is None:
        return False
    return trial.get("semantic_correct", trial["top1_correct"])


def reviewed_summary(rows: list[dict], arm: str) -> dict:
    def family_rate(values_by_family: list[list[bool]]) -> float | None:
        rates = [mean(values) for values in values_by_family if values]
        return mean(rates) if rates else None

    groups = [row["arms"][arm] for row in rows if arm in row["arms"]]
    top1 = [[v for v in (_semantic(t) for t in trials) if v is not None] for trials in groups]
    false_conf = [[t["confidence"] == "strong" and _semantic(t) is False for t in trials] for trials in groups]
    claims = [c for trials in groups for t in trials for c in t["claims"]]
    judged = [c["reviewer_supported"] and c["citations_resolve"] for c in claims if "reviewer_supported" in c]
    unjudged = sum(1 for c in claims if "reviewer_supported" not in c)
    return {"families": len(groups), "top1_semantic": family_rate(top1),
            "false_confidence_semantic": family_rate(false_conf),
            "evidence_support": mean(judged) if judged else None,
            "claims_judged": len(judged), "claims_unjudged": unjudged}


def reviewed_paired(rows: list[dict], challenger: str) -> dict:
    differences = []
    for row in rows:
        if row["ground_truth"] == "unresolved":
            continue
        c = [v for v in (_semantic(t) for t in row["arms"]["C"]) if v is not None]
        x = [v for v in (_semantic(t) for t in row["arms"][challenger]) if v is not None]
        if c and x:
            differences.append(mean(c) - mean(x))
    n = len(differences)
    interval = None
    if n > 1:
        rng = random.Random(20261208)
        samples = sorted(mean(rng.choices(differences, k=n)) for _ in range(2000))
        interval = [samples[49], samples[1949]]
    return {"families": n, "wins": sum(d > 0 for d in differences), "losses": sum(d < 0 for d in differences),
            "ties": sum(d == 0 for d in differences),
            "accuracy_difference": mean(differences) if n else None, "bootstrap_95_interval": interval}


# ---------------------------------------------------------------------------
# Gate evaluation
# ---------------------------------------------------------------------------

def _gate(name: str, checks: list[tuple[str, bool | None, str]]) -> dict:
    statuses = [ok for _, ok, _ in checks]
    status = "FAIL" if False in statuses else "PENDING" if None in statuses else "PASS"
    return {"gate": name, "status": status,
            "checks": [{"check": check, "status": "PASS" if ok else "PENDING" if ok is None else "FAIL",
                        "detail": detail} for check, ok, detail in checks]}


def _pp_check(paired: dict | None, minimum_pp: float) -> tuple[bool | None, str]:
    if not paired or paired.get("accuracy_difference") is None or not paired.get("bootstrap_95_interval"):
        return None, "no paired result"
    diff, low = paired["accuracy_difference"] * 100, paired["bootstrap_95_interval"][0] * 100
    return diff >= minimum_pp and low > 0, f"difference {diff:.1f}pp, 95% lower bound {low:.1f}pp (n={paired['families']})"


def evaluate_gates(scorecard: dict, protocol: dict, *, contamination: dict | None = None,
                   live_proof_passed: bool | None = None) -> dict:
    """Evaluate E0, P1 and external-release gates. Unreviewed inputs stay PENDING."""
    verify_protocol(protocol)
    t = protocol["thresholds"]
    reviewed = "reviewed_metrics" in scorecard
    paired = scorecard.get("reviewed_paired") if reviewed else None
    metrics = scorecard["metrics"]
    rm = scorecard.get("reviewed_metrics", {})
    held_out = scorecard["split"] == "held_out"
    gates = []

    gates.append(_gate("E0 — Benchmark ready", [
        ("protocol frozen for this corpus", protocol["corpus_sha256"] == scorecard["corpus_sha256"],
         protocol["protocol_sha256"][:12]),
        ("all four arms ran", all(arm in metrics and metrics[arm]["families"] > 0 for arm in "ABCD"),
         ", ".join(f"{arm}:{metrics.get(arm, {}).get('families', 0)}" for arm in "ABCD")),
        ("no runner errors in C/D", metrics["C"]["errors"] == 0 and metrics["D"]["errors"] == 0,
         f"C errors {metrics['C']['errors']}, D errors {metrics['D']['errors']}"),
        ("contamination check", None if contamination is None else contamination["status"] == "PASS",
         "not run" if contamination is None else contamination["status"]),
    ]))

    c = rm.get("C", {})
    support = c.get("evidence_support")
    gates.append(_gate("P0 — Evidence integrity", [
        ("zero invalid citations in C", metrics["C"]["invalid_citations"] == 0,
         f"{metrics['C']['invalid_citations']} invalid"),
        (f"evidence support ≥ {t['min_evidence_support']:.0%}",
         None if support is None or c.get("claims_unjudged") else support >= t["min_evidence_support"],
         "awaiting blinded review" if support is None else
         f"{support:.1%} of {c['claims_judged']} judged, {c['claims_unjudged']} unjudged"),
    ]))

    ok, detail = _pp_check(paired and paired.get("C_vs_D_eligible"), t["p1_c_minus_d_min_pp"])
    em = scorecard.get("reviewed_eligible_metrics", {})
    fc_c, fc_d = em.get("C", {}).get("false_confidence_semantic"), em.get("D", {}).get("false_confidence_semantic")
    gates.append(_gate("P1 — Passing-run value", [
        ("held-out split", held_out, scorecard["split"]),
        (f"C − D ≥ {t['p1_c_minus_d_min_pp']}pp on eligible, CI > 0",
         ok if reviewed else None, detail if reviewed else "awaiting blinded review"),
        ("no increase in false confidence", None if fc_c is None or fc_d is None else fc_c <= fc_d,
         f"C {fc_c}, D {fc_d}"),
    ]))

    ok_a, detail_a = _pp_check(paired and paired.get("C_vs_A"), t["release_c_minus_a_min_pp"])
    ok_b, detail_b = _pp_check(paired and paired.get("C_vs_B"), t["release_c_minus_b_min_pp"])
    abst = metrics["C"]["correct_abstention"]["rate"]
    cov = metrics["C"]["adjudicated_coverage"]["rate"]
    fc = c.get("false_confidence_semantic")
    gates.append(_gate("External release — Accuracy and reliability", [
        ("held-out split", held_out, scorecard["split"]),
        ("C beats A", ok_a if reviewed else None, detail_a if reviewed else "awaiting review"),
        ("C beats B", ok_b if reviewed else None, detail_b if reviewed else "awaiting review"),
        (f"correct abstention ≥ {t['min_correct_abstention']:.0%}",
         None if abst is None else abst >= t["min_correct_abstention"], f"{abst}"),
        (f"adjudicated coverage ≥ {t['min_adjudicated_coverage']:.0%}",
         None if cov is None else cov >= t["min_adjudicated_coverage"], f"{cov}"),
        (f"false confidence ≤ {t['max_false_confidence']:.0%}",
         None if fc is None else fc <= t["max_false_confidence"], f"{fc}"),
    ]))

    cost_b, cost_c = metrics["B"]["mean_cost_usd"], metrics["C"]["mean_cost_usd"]
    p95 = metrics["C"]["p95_seconds"]
    gates.append(_gate("External release — Cost and latency", [
        (f"C cost ≥ {t['min_cost_reduction_vs_b']:.0%} below B",
         None if cost_b in (None, 0) or cost_c is None else cost_c <= (1 - t["min_cost_reduction_vs_b"]) * cost_b,
         f"C {cost_c}, B {cost_b}"),
        (f"C p95 ≤ {t['max_p95_seconds']}s", None if p95 is None else p95 <= t["max_p95_seconds"], f"{p95}"),
    ]))

    gates.append(_gate("External release — Severe outcomes and live proof", [
        ("zero fabricated citations (C)", metrics["C"]["invalid_citations"] == 0, ""),
        ("no strong causal claims (gate off)", all(
            trial["confidence"] != "strong" for row in scorecard["results"] for trial in row["arms"]["C"]), ""),
        ("Phase 2 live proof", live_proof_passed, "owner-supplied"),
    ]))
    return {"scorecard_split": scorecard["split"], "protocol_sha256": protocol["protocol_sha256"],
            "evaluated_at": _now_iso(), "gates": gates}
