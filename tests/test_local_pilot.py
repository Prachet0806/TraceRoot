"""Local pilot command wiring and bind guard."""

from __future__ import annotations

import os
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from traceroot.cli import main
from traceroot.core import InputError, _connect, ingest_fixture
from traceroot.server import create_webhook_server


class LocalPilotTests(unittest.TestCase):
    def test_cli_fixture_to_cited_report(self) -> None:
        fixture = Path(__file__).parent.parent / "fixtures" / "failed-attempt.json"
        with TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "pilot.sqlite3")
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["--db", db_path, "ingest-fixture", str(fixture)]), 0)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--db", db_path, "report", "42", "9001", "1",
                                       "--format", "json"]), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["repository_id"], 42)
            self.assertTrue(report["groups"])
            self.assertIn("citation", report["groups"][0]["observations"][0])

    def test_readme_example_is_still_diagnosed(self) -> None:
        root = Path(__file__).parent.parent
        fixture = json.loads((root / "fixtures" / "failed-typecheck.json").read_text(encoding="utf-8"))
        with TemporaryDirectory() as tmp:
            report = ingest_fixture(Path(tmp) / "pilot.sqlite3", fixture)
        self.assertEqual(report["disposition"], "SUPPORTED_WITH_LIMITATIONS")
        claim = report["claims"][0]["text"].split("  [")[0]
        self.assertIn(claim, (root / "README.md").read_text(encoding="utf-8"))

    def test_container_bind_uses_configured_database(self) -> None:
        with patch.dict(os.environ, {
            "TRACEROOT_DB_PATH": "/data/pilot.sqlite3",
            "TRACEROOT_ALLOW_CONTAINER_BIND": "1",
            "TRACEROOT_WEBHOOK_SECRET": "test-secret",
        }), patch("traceroot.cli.serve_webhooks") as serve:
            self.assertEqual(main(["serve-webhooks", "--host", "0.0.0.0"]), 0)
        serve.assert_called_once_with("/data/pilot.sqlite3", "test-secret", "0.0.0.0", 8080)

    def test_non_loopback_bind_requires_explicit_container_setting(self) -> None:
        with patch.dict(os.environ, {"TRACEROOT_ALLOW_CONTAINER_BIND": ""}):
            self.assertEqual(main(["serve-webhooks", "--host", "0.0.0.0"]), 2)

    def test_create_token_generates_and_persists_secret(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "pilot.sqlite3"
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--db", str(db_path), "create-token", "123"]), 0)
            token = json.loads(output.getvalue())["token"]
            self.assertGreaterEqual(len(token), 32)
            conn = _connect(db_path)
            try:
                row = conn.execute("SELECT token_hash FROM api_token WHERE github_user_id=123").fetchone()
            finally:
                conn.close()
            self.assertIsNotNone(row)
            self.assertNotEqual(row["token_hash"], token)

    def test_postgres_url_fails_before_server_starts(self) -> None:
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRACEROOT_DATABASE_URL": "postgresql://example.invalid/traceroot",
        }):
            with self.assertRaises(InputError):
                create_webhook_server(Path(tmp) / "pilot.sqlite3", "test-secret", port=0)


if __name__ == "__main__":
    unittest.main()
