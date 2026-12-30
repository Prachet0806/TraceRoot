from __future__ import annotations

import unittest

from traceroot.benchmark import traceroot_runner
from traceroot.failure_reasoning import attribute_failed_step, explain_step

META=[{"number":1,"name":"Validate","conclusion":"failure",
       "started_at":"2026-12-09T10:00:00Z","completed_at":"2026-12-09T10:00:03Z"}]
PREFIX="2026-12-09T10:00:"
def action(*out):
    lines=(
        ("00.750", "##[start-action display=Validate;id=__run]"),
        *((f"03.{i+1}00", line) for i, line in enumerate(out)),
        ("03.900","##[end-action id=__run;outcome=failure;conclusion=failure]"),
    )
    return "".join(f"{PREFIX}{time}Z {line}\n" for time,line in lines)

def replay(log, mode, extra=None):
    jobs=[{"github_job_id":11,"name":"ci","conclusion":"failure","log":log,"steps":META}]
    if extra:
        jobs.append({**jobs[0],"github_job_id":12,"name":"other","log":extra})
    return traceroot_runner({"failing_attempt":{"repository_id":8,"github_run_id":9,"attempt_number":1,
                                               "conclusion":"failure","jobs":jobs},
                             "candidate_attempts":[],"ancestry_map":{}},
                            passing_context=False,evidence_mode=mode)

class EvidenceAblationTests(unittest.TestCase):
    def test_ordered_action_links_a_diagnostic_in_rounded_second(self):
        result=replay(action("##[error]Region must be set."),"attribution")
        self.assertIn("Region must be set",result.cause)
        claim=result.claims[0]
        self.assertEqual(len(claim["citations"]),4)
        self.assertIsNone(replay(action("##[error]Region must be set.").replace("id=__run;outcome","id=other;outcome"),
                                 "attribution").cause)

    def test_structured_explanation_adds_coverage_without_changing_attribution(self):
        log=action("Comparison failed.","Observed: prod","Expected: staging")
        self.assertIsNone(replay(log,"attribution").cause)
        self.assertIsNone(replay(action("Observed: prod","Expected: staging"),"explanation").cause)
        self.assertIn("expected staging, observed prod",replay(log,"explanation").cause)
        self.assertIsNone(replay(action("Comparison failed.","Observed: prod","Expected: staging","Expected: test"),"explanation").cause)
        self.assertIsNone(replay(action("##[error]Unexpected HTTP 504"),"explanation").cause)

    def test_withholds_a_message_the_step_carried_on_after(self):
        noise = [f"PASS suite {i}" for i in range(6)]
        self.assertIsNotNone(replay(action("##[error]Region must be set.", noise[0]), "explanation").cause)
        self.assertIsNone(replay(action("##[error]Region must be set.", *noise), "explanation").cause)

    def test_competing_jobs_keep_run_cause_unresolved(self):
        result=replay(action("Comparison failed.","Observed: prod","Expected: staging"),"explanation",
                      action("Assertion failed.","Observed: 2","Expected: 3"))
        self.assertIsNone(result.cause)
        self.assertEqual([claim["scope"] for claim in result.claims],["JOB_FAILED_STEP","JOB_FAILED_STEP"])

    def test_no_reliable_action_match_keeps_boundary_excluded(self):
        log=action("Comparison failed.","Observed: prod","Expected: staging")
        self.assertIsNone(explain_step(attribute_failed_step(log.replace("display=Validate","display=Cleanup"),
                                                              META),structured=True))
