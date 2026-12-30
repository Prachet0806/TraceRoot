"""GitHub OAuth user session exchange and repository-permission synchronization."""

from __future__ import annotations

import http.client
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Protocol

from .core import InputError, _connect, record_audit_event
from .github import MAX_JSON_BYTES, Response, _NoRedirect
from .server import create_user_token


class OAuthTransport(Protocol):
    def request(self, url: str, headers: Mapping[str, str], limit: int,
                method: str = "GET", body: bytes | None = None) -> Response: ...


class UrlOAuthTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, url: str, headers: Mapping[str, str], limit: int,
                method: str = "GET", body: bytes | None = None) -> Response:
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            with self._opener.open(req, timeout=15) as resp:
                raw = resp.read(limit + 1)
                if len(raw) > limit:
                    raise InputError("OAuth response exceeds limit")
                return Response(resp.status, raw, dict(resp.headers))
        except urllib.error.HTTPError as exc:
            return Response(exc.code, b"", dict(exc.headers))
        except (OSError, http.client.HTTPException) as exc:
            raise InputError("GitHub OAuth request failed") from exc


_PERMISSION_TO_ROLE = {
    "admin": "TENANT_ADMIN",
    "maintain": "MAINTAINER",
    "write": "MAINTAINER",
    "triage": "READER",
    "read": "READER",
}


class GitHubOAuthClient:
    """Exchange a GitHub OAuth code for a user identity and sync repository roles."""

    def __init__(self, client_id: str, client_secret: str,
                 transport: OAuthTransport | None = None) -> None:
        if not client_id or not client_secret:
            raise InputError("GitHub OAuth client_id and client_secret are required")
        self.client_id = client_id
        self.client_secret = client_secret
        self._transport = transport or UrlOAuthTransport()

    @classmethod
    def from_environment(cls, transport: OAuthTransport | None = None) -> GitHubOAuthClient:
        return cls(
            os.environ.get("TRACEROOT_GITHUB_OAUTH_CLIENT_ID", ""),
            os.environ.get("TRACEROOT_GITHUB_OAUTH_CLIENT_SECRET", ""),
            transport=transport,
        )

    def exchange_code(self, code: str) -> str:
        if not code or "\n" in code or "\r" in code:
            raise InputError("Valid OAuth code is required")
        payload = urllib.parse.urlencode({
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
        }).encode("utf-8")
        resp = self._transport.request(
            "https://github.com/login/oauth/access_token",
            {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded",
             "User-Agent": "TraceRoot/0.1"},
            MAX_JSON_BYTES, method="POST", body=payload,
        )
        if resp.status != 200:
            raise InputError("GitHub OAuth token exchange failed")
        data = json.loads(resp.body)
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise InputError("GitHub OAuth response missing access_token")
        return token

    def fetch_user(self, access_token: str) -> dict[str, Any]:
        resp = self._transport.request(
            "https://api.github.com/user",
            {"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json",
             "User-Agent": "TraceRoot/0.1"},
            MAX_JSON_BYTES,
        )
        if resp.status != 200:
            raise InputError("Failed to fetch GitHub user profile")
        data = json.loads(resp.body)
        uid = data.get("id")
        login = data.get("login")
        if not isinstance(uid, int) or uid <= 0 or not isinstance(login, str) or not login:
            raise InputError("Invalid GitHub user payload")
        return {"github_user_id": uid, "login": login}

    def fetch_repo_role(self, access_token: str, owner: str, repo: str, login: str) -> str | None:
        resp = self._transport.request(
            f"https://api.github.com/repos/{owner}/{repo}/collaborators/{login}/permission",
            {"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json",
             "User-Agent": "TraceRoot/0.1"},
            MAX_JSON_BYTES,
        )
        if resp.status in (403, 404):
            return None
        if resp.status != 200:
            raise InputError("Failed to verify GitHub repository permission")
        data = json.loads(resp.body)
        return _PERMISSION_TO_ROLE.get(data.get("permission", ""))


def exchange_oauth_session(db_path: str | Path, oauth_client: GitHubOAuthClient,
                           code: str, *, ttl_seconds: int = 3600) -> dict[str, Any]:
    """Authenticate GitHub user, sync roles across registered repos, and issue short-lived session token."""
    gh_token = oauth_client.exchange_code(code)
    user = oauth_client.fetch_user(gh_token)
    uid = user["github_user_id"]
    login = user["login"]

    synced: list[dict[str, Any]] = []
    # Ask GitHub for every role before writing, so sign-in never holds the database during network calls.
    with closing(_connect(db_path)) as conn:
        active = conn.execute("SELECT id, owner, name FROM repository WHERE installation_status='ACTIVE'").fetchall()
    roles = {r["id"]: oauth_client.fetch_repo_role(gh_token, r["owner"], r["name"], login) for r in active}
    with closing(_connect(db_path)) as conn, conn:
        repos = conn.execute("SELECT id, github_repo_id, installation_status FROM repository").fetchall()
        for r in repos:
            if r["installation_status"] != "ACTIVE":
                conn.execute("DELETE FROM user_role WHERE github_user_id=? AND repository_id=?",
                             (uid, r["id"]))
                continue
            role = roles.get(r["id"])
            if role is None:
                conn.execute("DELETE FROM user_role WHERE github_user_id=? AND repository_id=?",
                             (uid, r["id"]))
            else:
                conn.execute(
                    "INSERT INTO user_role (github_user_id, repository_id, role) VALUES (?,?,?) "
                    "ON CONFLICT(github_user_id, repository_id) DO UPDATE SET role=excluded.role",
                    (uid, r["id"], role),
                )
                synced.append({"repository_id": r["id"], "github_repo_id": r["github_repo_id"], "role": role})
                record_audit_event(conn, r["github_repo_id"], "OAUTH_ROLE_SYNCED", str(uid), r["id"], {"role": role})

    session_token = secrets.token_urlsafe(32)
    create_user_token(db_path, uid, session_token, ttl_seconds=ttl_seconds)
    return {"github_user_id": uid, "login": login, "session_token": session_token,
            "expires_in": ttl_seconds, "repositories": synced}
