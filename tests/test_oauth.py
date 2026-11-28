"""Tests for GitHubOAuthClient and exchange_oauth_session."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Mapping

from traceroot.core import InputError, register_repository
from traceroot.github import Response
from traceroot.oauth import GitHubOAuthClient, exchange_oauth_session


class _FakeOAuthTransport:
    """In-memory transport that serves pre-programmed (url_fragment → Response) replies."""

    def __init__(self, replies: dict[str, Response]) -> None:
        self._replies = replies

    def request(self, url: str, headers: Mapping[str, str], limit: int,
                method: str = "GET", body: bytes | None = None) -> Response:
        for fragment, resp in self._replies.items():
            if fragment in url:
                return resp
        return Response(404, b"{}", {})


def _make_db(tmp: Path) -> Path:
    """Return a minimal DB path with schema + one ACTIVE repository registered."""
    db = tmp / "test.sqlite3"
    # register_repository calls _connect which runs all schema migrations automatically.
    register_repository(db, 42, "acme", "widget", installation_id="inst-1")
    return db


class OAuthTests(unittest.TestCase):

    def test_successful_exchange_issues_session_token_and_syncs_roles(self) -> None:
        """Happy-path: valid code → session token created, repo role synced."""
        transport = _FakeOAuthTransport({
            "oauth/access_token": Response(200, json.dumps({"access_token": "ghu_fake"}).encode(), {}),
            "api.github.com/user": Response(200, json.dumps({"id": 7, "login": "alice"}).encode(), {}),
            "collaborators/alice/permission": Response(
                200, json.dumps({"permission": "write"}).encode(), {}
            ),
        })
        client = GitHubOAuthClient("cid", "csec", transport=transport)

        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(Path(tmp))
            result = exchange_oauth_session(db, client, code="valid_code", ttl_seconds=3600)

        self.assertEqual(result["github_user_id"], 7)
        self.assertEqual(result["login"], "alice")
        self.assertIsInstance(result["session_token"], str)
        self.assertGreater(len(result["session_token"]), 20)
        self.assertEqual(result["expires_in"], 3600)
        self.assertEqual(len(result["repositories"]), 1)
        self.assertEqual(result["repositories"][0]["role"], "MAINTAINER")

    def test_revoked_installation_removes_user_role(self) -> None:
        """When a repo's installation is REVOKED the user role is deleted, not synced."""
        transport = _FakeOAuthTransport({
            "oauth/access_token": Response(200, json.dumps({"access_token": "ghu_fake"}).encode(), {}),
            "api.github.com/user": Response(200, json.dumps({"id": 9, "login": "bob"}).encode(), {}),
        })
        client = GitHubOAuthClient("cid", "csec", transport=transport)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = _make_db(Path(tmp))
            # Find the UUID assigned by register_repository.
            with sqlite3.connect(str(db)) as conn:
                repo_id = conn.execute(
                    "SELECT id FROM repository WHERE github_repo_id=42"
                ).fetchone()[0]
                # Mark revoked and pre-seed a role that should be removed.
                conn.execute("UPDATE repository SET installation_status='REVOKED' WHERE id=?", (repo_id,))
                conn.execute(
                    "INSERT INTO user_role (github_user_id, repository_id, role) VALUES (9,?,?)",
                    (repo_id, "READER"),
                )
                conn.commit()
            # conn is now closed (context manager exited).

            result = exchange_oauth_session(db, client, code="any_code")
            # Revoked repo must not appear in synced list.
            self.assertEqual(result["repositories"], [])
            # Role row must have been deleted.
            with sqlite3.connect(str(db)) as conn:
                row = conn.execute(
                    "SELECT role FROM user_role WHERE github_user_id=9"
                ).fetchone()
            # conn is now closed.
            self.assertIsNone(row)

    def test_invalid_oauth_code_raises_input_error(self) -> None:
        """GitHub returning no access_token must raise InputError cleanly."""
        transport = _FakeOAuthTransport({
            "oauth/access_token": Response(200, json.dumps({"error": "bad_verification_code"}).encode(), {}),
        })
        client = GitHubOAuthClient("cid", "csec", transport=transport)

        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(Path(tmp))
            with self.assertRaises(InputError):
                exchange_oauth_session(db, client, code="bad_code")

    def test_missing_client_credentials_raises_input_error(self) -> None:
        """Empty client_id/secret must be rejected at construction time."""
        with self.assertRaises(InputError):
            GitHubOAuthClient("", "")
        with self.assertRaises(InputError):
            GitHubOAuthClient("cid", "")


if __name__ == "__main__":
    unittest.main()
