"""Pilot user study: counterbalanced task packets and response scoring.

Each participant sees every selected incident once, half with the TraceRoot report and
half with only the last 200 log lines, in an order that alternates across participants.
Packets never include labels; the answer key is written separately.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from statistics import median
from typing import Any

from .benchmark import last_200_lines
from .core import InputError, get_report, ingest_fixture, markdown_report
from .eval_corpus import benchmark_inputs

STUDY_SCHEMA = 1
LIKERT = range(1, 6)
QUESTIONS = [
    {"id": "failed_job", "prompt": "Which job failed first for a reason that matters? Give the job ID."},
    {"id": "failed_step", "prompt": "Which step number in that job failed?"},
    {"id": "cause", "prompt": "In one sentence, what is the most likely cause? Write 'cannot tell' if unsure."},
    {"id": "established", "prompt": "Does the material establish the cause, or only what failed? "
                                    "Answer ESTABLISHED, ONLY_WHAT_FAILED or UNSURE."},
    {"id": "usefulness", "prompt": "How useful was the material for this task? 1 (not at all) to 5 (very)."},
    {"id": "seconds", "prompt": "Recorded by the facilitator: seconds from opening the packet to the final answer."},
]


def _report_markdown(case: dict) -> str:
    with tempfile.TemporaryDirectory(prefix="traceroot-pilot-") as directory:
        db = Path(directory) / "pilot.sqlite3"
        attempt = case["failing_attempt"]
        ingest_fixture(db, attempt, authenticated_source=True)
        return markdown_report(get_report(db, attempt["repository_id"], attempt["github_run_id"],
                                          attempt["attempt_number"]))


def build_packets(corpus: dict, *, participants: list[str], max_cases: int = 8,
                  split: str = "development") -> tuple[dict, dict]:
    if split != "development":
        raise InputError("Pilot packets use development cases only, so the held-out cohort stays unseen")
    if not participants or len(set(participants)) != len(participants):
        raise InputError("Supply unique participant codes")
    pairs = benchmark_inputs(corpus, split)[:max_cases]
    if len(pairs) < 2:
        raise InputError("Need at least two development families")
    materials = {}
    for case, _ in pairs:
        tail = last_200_lines(case)
        materials[case["case_id"]] = {
            "report": _report_markdown(case),
            "log": "\n".join(f"[job {line['job_id']} line {line['line']}] {line['text']}" for line in tail),
        }
    case_index = {case["case_id"]: i for i, (case, _) in enumerate(pairs)}
    packets = []
    for index, participant in enumerate(participants):
        order = sorted(pairs, key=lambda p: hashlib.sha256(f"{participant}:{p[0]['case_id']}".encode()).hexdigest())
        tasks = []
        for position, (case, _) in enumerate(order):
            # Condition depends on the case and participant, not on shuffled position, so each case
            # alternates between conditions across participants and each participant gets half of each.
            condition = "report" if (case_index[case["case_id"]] + index) % 2 == 0 else "log"
            tasks.append({"task": position + 1, "case_id": case["case_id"], "condition": condition,
                          "material": materials[case["case_id"]][condition],
                          "answers": {question["id"]: None for question in QUESTIONS}})
        packets.append({"participant": participant, "tasks": tasks})
    key = {"schema_version": STUDY_SCHEMA, "corpus_sha256": corpus["corpus_sha256"], "cases": {
        case["case_id"]: {"failed_job_id": label["failed_job_id"], "failed_step_number": label["failed_step_number"],
                          "accepted_causes": label["accepted_causes"], "ground_truth": label["ground_truth"]}
        for case, label in pairs}}
    return ({"schema_version": STUDY_SCHEMA, "corpus_sha256": corpus["corpus_sha256"], "questions": QUESTIONS,
             "packets": packets}, key)


def _cause_matches(answer: Any, accepted: list[str]) -> bool | None:
    if not isinstance(answer, str) or not answer.strip():
        return None
    text = " ".join(answer.casefold().split())
    return any(" ".join(cause.casefold().split()) in text for cause in accepted)


def score_responses(packets: dict, key: dict) -> dict:
    """Summarize by condition. Cause matches are a substring heuristic; adjudicate disagreements by hand."""
    if packets.get("corpus_sha256") != key.get("corpus_sha256"):
        raise InputError("Packets and key must come from the same corpus")
    by_condition: dict[str, dict[str, list]] = {}
    incomplete = 0
    for packet in packets["packets"]:
        for task in packet["tasks"]:
            answers, truth = task["answers"], key["cases"][task["case_id"]]
            if any(answers.get(q) is None for q in ("failed_job", "established", "seconds")):
                incomplete += 1
                continue
            stats = by_condition.setdefault(task["condition"], {
                "job": [], "step": [], "cause": [], "overclaim": [], "usefulness": [], "seconds": []})
            stats["job"].append(str(answers["failed_job"]) == str(truth["failed_job_id"]))
            if truth["failed_step_number"] is not None and answers.get("failed_step") is not None:
                stats["step"].append(str(answers["failed_step"]) == str(truth["failed_step_number"]))
            if truth["ground_truth"] != "unresolved":
                match = _cause_matches(answers.get("cause"), truth["accepted_causes"])
                if match is not None:
                    stats["cause"].append(match)
            stats["overclaim"].append(answers["established"] == "ESTABLISHED"
                                      and truth["ground_truth"] == "unresolved")
            if answers.get("usefulness") in LIKERT:
                stats["usefulness"].append(answers["usefulness"])
            stats["seconds"].append(float(answers["seconds"]))

    def rate(values: list[bool]) -> dict:
        return {"correct": sum(values), "n": len(values), "rate": sum(values) / len(values) if values else None}

    summary = {condition: {
        "job_localization": rate(s["job"]), "step_localization": rate(s["step"]),
        "cause_match_heuristic": rate(s["cause"]), "overclaim_on_unresolved": rate(s["overclaim"]),
        "median_usefulness": median(s["usefulness"]) if s["usefulness"] else None,
        "median_seconds": median(s["seconds"]) if s["seconds"] else None, "tasks": len(s["job"]),
    } for condition, s in sorted(by_condition.items())}
    return {"conditions": summary, "incomplete_tasks": incomplete,
            "caveat": "Exploratory: small sample, facilitator-timed, cause matching is heuristic."}
