from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from traceroot.benchmark import LLMLogTail, last_200_lines, run_benchmark
from traceroot.cli import main
from traceroot.core import InputError, _connect, ingest_fixture
from traceroot.eval_corpus import collect, discover, freeze, label_template, read_json, write_json
from traceroot.github import GitHubClient, Response
from traceroot.knowledge import OpenAIModelAdapter


class GitHubTransport:
    def __init__(self, *, public=True):
        self.public = public
        self.calls = []

    def request(self, url, headers, limit):
        self.calls.append((url, headers))
        if url.endswith("/repos/example/project"):
            data = {"id": 42, "private": not self.public}
        elif "/actions/runs?status=" in url:
            data = {"workflow_runs": [
                {"id": 8, "run_attempt": 1, "conclusion": "failure", "event": "push",
                 "workflow_id": 1, "head_branch": "main", "run_started_at": "2026-12-08T10:00:00Z"},
                {"id": 7, "run_attempt": 1, "conclusion": "success", "event": "push",
                 "workflow_id": 1, "head_branch": "main", "updated_at": "2026-12-08T09:30:00Z"},
            ]}
        elif "/attempts/1/jobs?" in url:
            failed = "/runs/8/" in url
            jobs = [{"id": 81 if failed else 71, "run_id": 8 if failed else 7,
                     "name": "build", "status": "completed", "conclusion": "failure" if failed else "success",
                     "check_run_url": f"https://api.github.com/check-runs/{81 if failed else 71}",
                     "completed_at": "2026-12-08T10:30:00Z" if failed else "2026-12-08T09:30:00Z",
                     "steps": [{"number": 2, "name": "Tests", "conclusion": "failure" if failed else "success"}]}]
            if failed:
                jobs.append({**jobs[0], "id": 82, "name": "expired-log",
                             "check_run_url": "https://api.github.com/check-runs/82"})
            data = {"jobs": jobs}
        elif url.endswith(("/runs/7/attempts/1", "/runs/8/attempts/1")):
            run = int(url.split("/")[-3])
            data = {"id": run, "run_attempt": 1, "repository": {"id": 42},
                    "workflow_id": 1, "event": "push", "head_sha": f"deadbeef{run}",
                    "head_branch": "main", "conclusion": "failure" if run == 8 else "success"}
        elif url.endswith("/jobs/81/logs"):
            body = b"token=ghp_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ\n" + b"preamble\n" * 203
            body += b"Traceback (most recent call last):\nImportError: package missing\n"
            return Response(200, body, {})
        elif url.endswith("/jobs/82/logs"):
            return Response(410, b"", {})
        elif url.endswith("/compare/deadbeef7...deadbeef8"):
            data = {"status": "ahead", "ahead_by": 1}
        else:
            raise AssertionError(url)
        return Response(200, json.dumps(data).encode(), {})


class ModelTransport:
    def __init__(self, citation=None):
        self.calls = []
        self.citation = citation or {"job_id": 81, "line_start": 206, "line_end": 206}

    def post_json(self, url, headers, payload, timeout=20):
        self.calls.append(payload)
        content = {"cause": "ImportError: package missing", "confidence": "strong",
                   "citations": [self.citation]}
        response = {"choices": [{"message": {"content": json.dumps(content)}}],
                    "usage": {"prompt_tokens": 400, "completion_tokens": 25}}
        return Response(200, json.dumps(response).encode(), {})


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.transport = GitHubTransport()
        self.client = GitHubClient("test-token", self.transport)
        self.manifest = discover(self.client, ["example/project"], per_repo=1, pages=2)
        self.snapshot = collect(self.client, self.manifest)
        self.case = self.snapshot["cases"][0]
        self.labels = label_template(self.snapshot)
        self.labels["labels"][0].update(
            split="development", category="configuration", ground_truth="confirmed_fix",
            failed_job_id=81, failed_step_number=2, accepted_causes=["ImportError: package missing"],
            supporting_spans=[{"job_id": 81, "line_start": 205, "line_end": 206}],
            baseline_eligible=False, reviewers=["reviewer"], adjudication="Confirmed by the incident owner.",
        )

    def test_collection_redacts_logs_retains_expiration_and_records_job_identity(self):
        self.assertEqual(self.manifest["samples"][0]["candidates"], [{"run_id": 7, "attempt": 1}])
        self.assertEqual(self.case["case_id"], "42:8:1")
        self.assertEqual(self.case["failing_attempt"]["jobs"][1]["log_status"], "UNAVAILABLE")
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz", json.dumps(self.snapshot))
        self.assertEqual(self.case["candidate_attempts"][0]["github_run_id"], 7)
        self.assertNotIn("checkout_status", self.case["failing_attempt"]["jobs"][0])

    def test_collection_reads_time_bounded_job_attestations_and_freezes_ancestry(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "source.sqlite3"
            for attempt in [self.case["failing_attempt"], *self.case["candidate_attempts"]]:
                job = attempt["jobs"][0]
                job.update(checkout_status="INSTRUMENTED_CHECKOUT", checked_out_sha=attempt["head_sha"])
                ingest_fixture(database, attempt)
                with closing(_connect(database)) as conn, conn:
                    conn.execute("INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (str(job["github_job_id"]), str(job["github_job_id"]), "token-hash", 42,
                                  attempt["github_run_id"], 1, job["check_run_id"], "CHECKOUT_ATTESTATION",
                                  "payload-hash", "JOB_SUBMITTED", None, attempt["completed_at_epoch"] - 1))
            candidates = collect(self.client, self.manifest, checkout_db=database)
            case = candidates["cases"][0]
            self.assertEqual(case["ancestry_map"], {"deadbeef7->deadbeef8": {"status": "BEHIND", "behind_by": 1}})
            with closing(_connect(database)) as conn, conn:
                conn.execute("UPDATE job_submission SET created_at=created_at+2 WHERE check_run_id=71")
            case = collect(self.client, self.manifest, checkout_db=database)["cases"][0]
            self.assertEqual(case["ancestry_map"], {})

    def test_private_repository_rejected_before_actions_requests(self):
        transport = GitHubTransport(public=False)
        with self.assertRaisesRegex(InputError, "public GitHub"):
            collect(GitHubClient("test-token", transport), self.manifest)
        self.assertEqual(len(transport.calls), 1)

    def test_labels_reject_unresolvable_spans_and_snapshot_changes(self):
        self.labels["labels"][0]["supporting_spans"][0]["line_end"] = 207
        with self.assertRaisesRegex(InputError, "Unresolvable"):
            freeze(self.snapshot, self.labels)
        self.snapshot["exclusions"].append({"reason": "modified"})
        with self.assertRaisesRegex(InputError, "exact evidence"):
            freeze(self.snapshot, self.labels)

    def test_benchmark_runs_four_arms_without_passing_labels_to_model(self):
        corpus = freeze(self.snapshot, self.labels)
        transport = ModelTransport()
        model = LLMLogTail(OpenAIModelAdapter("test-key", "pinned-test", transport),
                           input_per_million=2, output_per_million=5)
        with self.assertRaisesRegex(InputError, "call cap"):
            run_benchmark(corpus, "development", model, compute_per_hour=1, max_model_calls=2)
        self.assertFalse(transport.calls)
        report = run_benchmark(corpus, "development", model, compute_per_hour=1, max_model_calls=3)
        arms = report["results"][0]["arms"]
        self.assertEqual(set(arms), set("ABCD"))
        self.assertTrue(arms["A"][0]["top1_correct"])
        self.assertTrue(all(result["top1_correct"] for result in arms["B"]))
        self.assertEqual(arms["B"][0]["provider_cost_usd"], 0.000925)
        self.assertEqual(arms["C"][0]["baseline_status"], "NO_ELIGIBLE_BASELINE")
        self.assertIsNone(arms["D"][0]["baseline_status"])
        self.assertEqual(arms["C"][0]["claims"], arms["D"][0]["claims"])
        self.assertTrue(arms["D"][0]["claims"][0]["citations_resolve"])
        self.assertEqual(len(transport.calls), 3)
        transmitted = json.loads(transport.calls[0]["messages"][1]["content"])
        self.assertEqual(transmitted, last_200_lines(self.case))
        self.assertEqual((len(transmitted), transmitted[0]["line"], transmitted[-1]["line"]), (200, 7, 206))
        self.assertEqual(transport.calls[0]["max_completion_tokens"], 512)

    def test_passing_run_ablation_drops_qualified_candidates_and_frozen_ancestry(self):
        failed_job = self.case["failing_attempt"]["jobs"][0]
        passing_job = self.case["candidate_attempts"][0]["jobs"][0]
        for job, sha in ((failed_job, "deadbeef8"), (passing_job, "deadbeef7")):
            job.update(checkout_status="INSTRUMENTED_CHECKOUT", checked_out_sha=sha)
        self.case["ancestry_map"]["deadbeef7->deadbeef8"] = {"status": "BEHIND", "behind_by": 1}
        self.labels["snapshot_sha256"] = label_template(self.snapshot)["snapshot_sha256"]
        self.labels["labels"][0].update(baseline_eligible=True, expected_baseline_job_id=71)
        model = LLMLogTail(OpenAIModelAdapter("key", "pinned", ModelTransport()),
                           input_per_million=2, output_per_million=5)
        result = run_benchmark(freeze(self.snapshot, self.labels), "development", model,
                               compute_per_hour=1, max_model_calls=3)
        arms = result["results"][0]["arms"]
        self.assertEqual(arms["C"][0]["selected_baseline_job_id"], 71)
        self.assertTrue(arms["C"][0]["baseline_correct"])
        self.assertEqual(arms["C"][0]["outcome"], "ABSTAINED")
        self.assertIsNone(arms["D"][0]["selected_baseline_job_id"])
        self.assertEqual(len(arms["C"][0]["claims"]), len(arms["D"][0]["claims"]) + 1)

    def test_model_citation_outside_visible_log_tail_is_flagged(self):
        model = LLMLogTail(OpenAIModelAdapter("key", "pinned", ModelTransport(
            {"job_id": 81, "line_start": 1, "line_end": 1})), input_per_million=2, output_per_million=5)
        result = run_benchmark(freeze(self.snapshot, self.labels), "development", model,
                               compute_per_hour=1, max_model_calls=3)
        self.assertEqual(result["metrics"]["B"]["invalid_citations"], 3)
        self.assertEqual(result["metrics"]["B"]["citation_resolvability"]["rate"], 0)

    def test_cli_writes_new_files_and_seals_the_selected_split(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshots, labels, output = (Path(directory) / filename
                                         for filename in ("snapshot.json", "labels.json", "corpus.json"))
            write_json(snapshots, self.snapshot)
            write_json(labels, self.labels)
            with patch("builtins.print"):
                self.assertEqual(main(["eval-freeze", str(snapshots), str(labels), str(output)]), 0)
                self.assertEqual(main(["eval-freeze", str(snapshots), str(labels), str(output)]), 2)
            result = read_json(output)
            self.assertEqual(result["corpus_sha256"], freeze(self.snapshot, self.labels)["corpus_sha256"])
