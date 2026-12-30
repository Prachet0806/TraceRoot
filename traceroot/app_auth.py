"""GitHub App installation-token rotation.

Private key material stays in a configured local file or secret-mounted path.
The generated JWT and installation token are never persisted or logged.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .github import GitHubClient, GitHubError, RateLimitError, Response


class AppAuthenticationError(RuntimeError):
    pass


class InstallationUnavailableError(AppAuthenticationError):
    """GitHub refused to mint a token because the installation is gone or suspended.

    A 404 or 403 from the installation access-token endpoint, after the App JWT
    was accepted, is the worker's own observation of revocation.
    """


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class InstallationTokenProvider:
    def __init__(self, app_id: str, installation_id: str, private_key_path: str | Path,
                 opener: Any = None) -> None:
        if not app_id.isdecimal() or not installation_id.isdecimal():
            raise AppAuthenticationError("Numeric app and installation IDs are required")
        self.app_id = app_id
        self.installation_id = installation_id
        self.private_key_path = Path(private_key_path)
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()
        self._opener = opener

    def invalidate(self) -> None:
        """Drop the cached token, e.g. after GitHub answered 401 to it."""
        with self._lock:
            self._token, self._expires_at = None, 0.0

    @classmethod
    def from_environment(cls) -> InstallationTokenProvider:
        app_id = os.environ.get("TRACEROOT_GITHUB_APP_ID", "")
        installation_id = os.environ.get("TRACEROOT_GITHUB_INSTALLATION_ID", "")
        key_path = os.environ.get("TRACEROOT_GITHUB_PRIVATE_KEY_PATH", "")
        if not key_path:
            raise AppAuthenticationError("TRACEROOT_GITHUB_PRIVATE_KEY_PATH is required")
        return cls(app_id, installation_id, key_path)

    def _app_jwt(self) -> str:
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding
        except ImportError as exc:
            raise AppAuthenticationError("Install the cryptography dependency for GitHub App auth") from exc
        try:
            key_bytes = self.private_key_path.read_bytes()
            key = serialization.load_pem_private_key(key_bytes, password=None)
        except (OSError, ValueError, TypeError) as exc:
            raise AppAuthenticationError("Could not load GitHub App private key") from exc
        now = int(time.time())
        header = {"alg": "RS256", "typ": "JWT"}
        payload = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        encoded = ".".join(_base64url(json.dumps(part, separators=(",", ":")).encode())
                           for part in (header, payload))
        signature = key.sign(encoded.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return encoded + "." + _base64url(signature)

    def get(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires_at - 300:
                return self._token
            request = urllib.request.Request(
                f"https://api.github.com/app/installations/{self.installation_id}/access_tokens",
                data=b"{}",
                method="POST",
                headers={"Authorization": "Bearer " + self._app_jwt(),
                         "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28",
                         "Content-Type": "application/json",
                         "User-Agent": "TraceRoot/0.1"})
            opener = self._opener or urllib.request.build_opener(_NoRedirect)
            try:
                with opener.open(request, timeout=20) as response:
                    if response.status != 201:
                        raise AppAuthenticationError("GitHub did not create an installation token")
                    raw = response.read(100_001)
                    if len(raw) > 100_000:
                        raise AppAuthenticationError("Installation-token response too large")
                    body = json.loads(raw)
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read(65_536)
                except (OSError, http.client.HTTPException):
                    body = b""
                try:
                    GitHubClient._raise_access_error(Response(exc.code, body, dict(exc.headers)))
                except RateLimitError as limited:
                    raise AppAuthenticationError("GitHub rate limited the installation-token request") from limited
                except GitHubError:
                    pass  # classified by status below
                if exc.code in (403, 404):
                    raise InstallationUnavailableError(
                        f"GitHub refused an installation token: HTTP {exc.code}") from None
                raise AppAuthenticationError(
                    f"GitHub installation-token request failed: HTTP {exc.code}") from None
            except (OSError, http.client.HTTPException, ValueError) as exc:
                raise AppAuthenticationError("GitHub installation-token request failed") from exc
            token = body.get("token")
            expires = body.get("expires_at")
            if not isinstance(token, str) or not isinstance(expires, str):
                raise AppAuthenticationError("Invalid installation-token response")
            try:
                expiry = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
            except ValueError as exc:
                raise AppAuthenticationError("Invalid installation-token expiry") from exc
            if expiry <= time.time() + 300:
                raise AppAuthenticationError("Installation token expires too soon")
            self._token, self._expires_at = token, expiry
            return token


def configured_token(provider: InstallationTokenProvider | None = None) -> str:
    """Use an explicit short-lived token for local pilots or rotate an App token."""
    supplied = os.environ.get("TRACEROOT_GITHUB_TOKEN")
    if supplied:
        return supplied
    return (provider or InstallationTokenProvider.from_environment()).get()
