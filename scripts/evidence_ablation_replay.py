"""Replay one frozen step-evidence arm without importing the working-tree code."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path


def verify_freeze(root: Path) -> str:
    manifest = json.loads((root / "freeze.json").read_text(encoding="utf-8"))
    expected = manifest.pop("freeze_sha256")
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != expected:
        raise ValueError("Frozen manifest hash mismatch")
    for name, checksum in manifest["files"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(f"Frozen input mismatch for {name}")
    package = root / "traceroot"
    if {path.relative_to(root).as_posix() for path in package.glob("*.py")} != {
            name for name in manifest["files"] if name.startswith("traceroot/") and name.endswith(".py")}:
        raise ValueError("Frozen package contains undeclared sources")
    return expected


def job_links(job: dict, mode: str) -> tuple[int | None, set[int]]:
    from traceroot.step_evidence import link_failed_step, link_timed_diagnostic, normalize_steps
    log, steps = job["log"], normalize_steps(job.get("steps"))
    if mode != "current":
        from traceroot.failure_reasoning import attribute_failed_step
        step = attribute_failed_step(log, steps)
        if step:
            return steps[step.metadata_line - 1]["number"], {line for line, _ in step.lines}
    timed = link_timed_diagnostic(log, steps)
    if timed:
        return steps[timed.step_line - 1]["number"], {timed.log_line}
    linked = link_failed_step(log)
    if linked:
        name = linked.command.casefold().removeprefix("run ")
        matches = [step["number"] for step in steps if step["conclusion"] == "failure"
                   and step["name"].casefold().removeprefix("run ") == name]
        if len(matches) == 1:
            return matches[0], {linked.diagnostic_start}
    return None, set()


def stage_scores(case: dict, label: dict, mode: str) -> dict:
    links = {job["github_job_id"]: job_links(job, mode) for job in case["failing_attempt"]["jobs"]
             if job["conclusion"] == "failure"}
    reference = label.get("failed_step_number")
    selected = links.get(label["failed_job_id"], (None, set()))[0]
    spans = label.get("decisive_spans", label["supporting_spans"])
    recall = (any(links.get(span["job_id"], (None, set()))[1].intersection(
        range(span["line_start"], span["line_end"] + 1)) for span in spans) if spans else None)
    return {"step_correct": selected == reference if reference is not None else None,
            "decisive_span_recalled": recall}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("freeze", type=Path)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", required=True, choices=("current", "attribution", "explanation"))
    parser.add_argument("--split", default="held_out", choices=("development", "held_out"))
    args = parser.parse_args()
    root = args.freeze.resolve()
    checksum = verify_freeze(root)
    sys.path.insert(0, str(root))
    import traceroot
    from traceroot.benchmark import _score, _summary, traceroot_runner
    from traceroot.eval_corpus import benchmark_inputs, read_json, write_json
    if not Path(traceroot.__file__).resolve().is_relative_to(root):
        raise RuntimeError("Replay imported outside the frozen checkout")
    corpus = read_json(args.corpus)
    rows = []
    for case, label in benchmark_inputs(corpus, args.split):
        options = {} if args.mode == "current" else {"evidence_mode": args.mode}
        begin = time.perf_counter()
        diagnosis = traceroot_runner(case, passing_context=True, **options)
        result = _score(diagnosis, case, label, time.perf_counter() - begin, 0)
        result["cost_usd"] = None
        rows.append({"case_id": case["case_id"], "source": case["source"],
                     "ground_truth": label["ground_truth"], "category": label["category"],
                     "stage": stage_scores(case, label, args.mode), "arms": {"result": [result]}})
    if verify_freeze(root) != checksum:
        raise RuntimeError("Frozen checkout changed during replay")
    stages = {}
    for key in ("step_correct", "decisive_span_recalled"):
        scores = [row["stage"][key] for row in rows if row["stage"][key] is not None]
        stages[key] = {"correct": sum(scores), "evaluated": len(scores)}
    write_json(args.output, {"mode": args.mode, "split": args.split, "freeze_sha256": checksum,
                             "corpus_sha256": corpus["corpus_sha256"], "rows": rows,
                             "metrics": _summary(rows, "result"), "stages": stages})


if __name__ == "__main__":
    main()
