from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.core import ConflictError, delete_evidence, get_cited_lines, ingest_fixture
from traceroot.diagnosis import publish_diagnosis_revision
from traceroot.step_evidence import link_timed_diagnostic, normalize_steps


def step(number, name, outcome, first=None, last=None):
    return {"number":number,"name":name,"conclusion":outcome,
            "started_at":f"2026-12-09T10:00:{first}Z" if first else None,
            "completed_at":f"2026-12-09T10:00:{last}Z" if last else None}


def line(seconds, detail):
    return f"2026-12-09T10:00:{seconds}Z {detail}\n"


class TimedStepTests(unittest.TestCase):
    def test_requires_exclusive_time_window_and_actionable_diagnostic(self):
        good=step(2,"validate project","failure","10","15")
        before=step(1,"initialize","success","05","10")
        skipped=step(3,"upload","skipped")
        steps=normalize_steps([good,before,skipped])
        output=line("12.2000000","##[error]Region must be set.")
        finding=link_timed_diagnostic(output,steps)
        self.assertEqual((finding.step_name,finding.step_line,finding.log_line),("validate project",2,1))
        for why, log, timeline in (
            ("rounded start",line("10.9999999","Region must be set."),steps),
            ("rounded end",line("15.0000000","Region must be set."),steps),
            ("overlap",output,normalize_steps([good,step(1,"busy","success","05","12")])),
            ("missing",output,normalize_steps([good,step(1,"busy","success","05")])),
            ("multiple",output,normalize_steps([good,step(1,"busy","failure","05","09")])),
            ("preamble",line("11","##[group]Run validation")+output+line("13","##[endgroup]"),steps),
            ("opaque",line("12","##[error]Unexpected HTTP 504"),steps),
            ("conflict",output+line("13","##[error]Input must be nonempty."),steps),
        ):
            with self.subTest(why=why):
                self.assertIsNone(link_timed_diagnostic(log,timeline))

    def test_snapshot_citations_replay_and_withdrawal(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/"timed.sqlite"
            value={"repository_id":9,"github_run_id":12,"attempt_number":1,"conclusion":"failure",
                   "jobs":[{"github_job_id":13,"name":"validate","conclusion":"failure",
                            "log":line("12","##[error]Region must be set."),
                            "steps":[step(1,"validate project","failure","10","15")]}]}
            first=ingest_fixture(db,value,authenticated_source=True)
            self.assertEqual(first,ingest_fixture(db,value,authenticated_source=True))
            report=publish_diagnosis_revision(db,9,12,1)
            self.assertEqual(report["claims"][0]["rule_id"],"timed-step-diagnostic")
            refs=report["claims"][0]["evidence_links"]
            timeline=next(link for link in refs if link.get("source_kind")=="STEP_TIMELINE")
            cited=get_cited_lines(db,timeline["evidence_version_id"],timeline["content_hash"],
                                  **timeline["span"])
            self.assertIn('"conclusion": "failure"',cited)
            value["jobs"][0]["steps"][0]["completed_at"]="2026-12-09T10:00:16Z"
            with self.assertRaises(ConflictError):
                ingest_fixture(db,value,authenticated_source=True)
            self.assertEqual(delete_evidence(db,timeline["evidence_version_id"]),2)
            self.assertEqual(publish_diagnosis_revision(db,9,12,1)["disposition"],"INCONCLUSIVE")
