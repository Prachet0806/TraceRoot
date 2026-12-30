from __future__ import annotations

import unittest

from traceroot.core import InputError
from traceroot.eval_corpus import freeze
from traceroot.pilot_study import build_packets, score_responses
from tests.test_eval_protocol import fill_labels, make_snapshot


class PilotStudyTests(unittest.TestCase):
    def setUp(self):
        snapshot = make_snapshot(4, 1)
        labels = fill_labels(snapshot)
        for label in labels["labels"]:
            label["split"] = "development"
        self.corpus = freeze(snapshot, labels)

    def test_packets_counterbalance_conditions_and_hide_labels(self):
        packets, key = build_packets(self.corpus, participants=["P1", "P2"], max_cases=4)
        first, second = packets["packets"]
        self.assertEqual(len(first["tasks"]), 4)
        conditions = [task["condition"] for task in first["tasks"]]
        self.assertEqual(conditions.count("report"), 2)
        by_case = lambda packet: {t["case_id"]: t["condition"] for t in packet["tasks"]}
        self.assertTrue(any(by_case(first)[c] != by_case(second)[c] for c in by_case(first)))
        report = next(t for t in first["tasks"] if t["condition"] == "report")["material"]
        self.assertIn("Disposition", report)
        self.assertNotIn("accepted_causes", str(packets))
        self.assertEqual(len(key["cases"]), 4)
        with self.assertRaises(InputError):
            build_packets(self.corpus, participants=["P1"], split="held_out")

    def test_scoring_reports_localization_overclaim_and_incomplete_tasks(self):
        packets, key = build_packets(self.corpus, participants=["P1"], max_cases=4)
        tasks = packets["packets"][0]["tasks"]
        for task in tasks[:-1]:
            truth = key["cases"][task["case_id"]]
            task["answers"].update(failed_job=truth["failed_job_id"], established="ESTABLISHED",
                                   cause=(truth["accepted_causes"] or ["cannot tell"])[0],
                                   usefulness=4, seconds=90)
        summary = score_responses(packets, key)
        self.assertEqual(summary["incomplete_tasks"], 1)
        total = sum(c["tasks"] for c in summary["conditions"].values())
        self.assertEqual(total, 3)
        overclaims = sum(c["overclaim_on_unresolved"]["correct"] for c in summary["conditions"].values())
        unresolved_answered = sum(1 for t in tasks[:-1] if key["cases"][t["case_id"]]["ground_truth"] == "unresolved")
        self.assertEqual(overclaims, unresolved_answered)


if __name__ == "__main__":
    unittest.main()
