from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.core import delete_evidence, get_cited_lines, get_report, ingest_fixture, markdown_report
from traceroot.diagnosis import publish_diagnosis_revision
from traceroot.direct_diagnosis import find_direct_mechanism


CHECKBOX = (
    "##[error]The 'Contributor agreement' checkbox in the pull request must be checked.\n"
    "##[error]Process completed with exit code 1.\n"
)
SETUP = (
    "##[group]Run actions/setup-python@v6\n"
    "##[error]The version '3.8' with architecture 'arm64' was not found for Ubuntu 24.04.\n"
)
MYPY = (
    'pkg/base.py:145: error: Incompatible types in assignment (expression has\n'
    'type "Sequence[str]", base class "Base" defined the type as "list[str]")\n'
    ' [assignment]\n'
    'Found 1 error in 1 file (checked 6 source files)\n'
    'typing: exit 1 (0.25 seconds) /tmp/pkg> mypy pid=91\n'
)
LINKS = (
    'docs/example.rst:40: WARNING: broken link: example.html (file not found)\n'
    'docs-checklinks: exit 1 (0.25 seconds) /tmp/pkg> sphinx-build -W -b linkcheck . _build pid=91\n'
)
PYTEST = (
    '======================= FAILURES =======================\n'
    '______________________ test_example ___________________\n'
    '    with pytest.raises(package.ExpectedError):\n'
    '>       call_function()\n'
    '    if value > limit:\n'
    '>       raise ActualError("bad value")\n'
    'E       package.ActualError: bad value\n'
    '================== 1 failed, 5 passed in 0.3s ===========\n'
)


class DirectDiagnosisTests(unittest.TestCase):
    def test_requires_contextual_evidence(self):
        for log, rule in (
            (CHECKBOX, "required-checkbox"),
            (SETUP, "setup-python-unavailable"),
            (MYPY, "mypy-incompatible-override"),
            (LINKS, "sphinx-linkcheck-warnings"),
            (PYTEST, "pytest-exception-mismatch"),
        ):
            with self.subTest(rule=rule):
                mechanism = find_direct_mechanism(log)
                self.assertEqual(mechanism.rule, rule)
                self.assertTrue(all(1 <= a <= b <= len(log.splitlines()) for a, b in mechanism.spans))

        for log in (
            "urllib.error.HTTPError: HTTP Error 404: Not Found\n",
            CHECKBOX.splitlines()[0],
            SETUP.replace("actions/setup-python@v6", "./unrelated-script.sh"),
            MYPY.replace("exit 1", "exit 0"),
            LINKS.replace(" -W", ""),
            PYTEST.replace("1 failed", "2 failed"),
            CHECKBOX + SETUP,
        ):
            with self.subTest(log=log):
                self.assertIsNone(find_direct_mechanism(log))

    def test_initial_and_republished_claims_resolve_and_are_purged_on_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "trace.sqlite3"
            initial = ingest_fixture(db, {
                "repository_id": 1, "github_run_id": 2, "attempt_number": 1, "conclusion": "failure",
                "jobs": [{"github_job_id": 3, "name": "check", "conclusion": "failure", "log": CHECKBOX}],
            })
            revised = publish_diagnosis_revision(db, 1, 2, 1)
            for report in (initial, revised):
                self.assertEqual(report["disposition"], "SUPPORTED_WITH_LIMITATIONS")
                claim = report["claims"][0]
                self.assertEqual(claim["scope"], "FAILED_STEP")
                self.assertIn("lines 1-2 (AVAILABLE)", markdown_report(report))
                link, = claim["evidence_links"]
                self.assertEqual(get_cited_lines(db, link["evidence_version_id"], link["content_hash"],
                                                 **link["span"]), CHECKBOX.rstrip("\n"))
            self.assertEqual(delete_evidence(db, link["evidence_version_id"]), 2)
            deleted = get_report(db, 1, 2, 1)
            self.assertEqual(deleted["disposition"], "INCONCLUSIVE")
            self.assertEqual(deleted["claims"][0]["text"], "[DELETED]")
            self.assertEqual(publish_diagnosis_revision(db, 1, 2, 1)["claims"], [])

    def test_multiple_failed_jobs_do_not_produce_one_ranked_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            report = ingest_fixture(Path(directory) / "trace.sqlite3", {
                "repository_id": 1, "github_run_id": 2, "attempt_number": 1, "conclusion": "failure",
                "jobs": [{"github_job_id": 3, "name": "check", "conclusion": "failure", "log": CHECKBOX},
                         {"github_job_id": 4, "name": "build", "conclusion": "failure", "log": ""}],
            })
            self.assertEqual(report["disposition"], "INCONCLUSIVE")
