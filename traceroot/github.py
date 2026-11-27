"""Bounded GitHub Actions collector for the local P0 pipeline.

The caller supplies a short-lived installation token. This module never creates
GitHub App credentials and never sends that token to a log redirect host.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Mapping, Protocol

from .core import InputError, MAX_LOG_BYTES


API_ROOT = "https://api.github.com"
MAX_JSON_BYTES = 2_000_000
MAX_JOBS = 500
_SLUG = re.compile(r"^[A-Za-z0-9_.-]+$")


class GitHubError(RuntimeError):
    pass


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    headers: Mapping[str, str]


class Transport(Protocol):
    def request(self, url: str, headers: Mapping[str, str], limit: int) -> Response: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


class UrlTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, url: str, headers: Mapping[str, str], limit: int) -> Response:
        request = urllib.request.Request(url, headers=dict(headers))
        try:
            with self._opener.open(request, timeout=20) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise GitHubError("GitHub response exceeds configured limit")
                return Response(response.status, body, dict(response.headers))
        except urllib.error.HTTPError as exc:
            # HTTPError exposes the 302 Location when redirects are disabled.
            return Response(exc.code, b"", dict(exc.headers))
        except urllib.error.URLError as exc:
            raise GitHubError("GitHub request failed") from exc


class GitHubClient:
    def __init__(self, installation_token: str, transport: Transport | None = None) -> None:
        if not installation_token or "\n" in installation_token or "\r" in installation_token:
            raise InputError("A short-lived GitHub installation token is required")
        self._token = installation_token
        self._transport = transport or UrlTransport()

    def _api(self, path: str) -> Response:
        response = self._transport.request(API_ROOT + path, {
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "TraceRoot/0.1",
        }, MAX_JSON_BYTES)
        return response

    def _json(self, path: str) -> dict:
        response = self._api(path)
        if response.status != 200:
            raise GitHubError(f"GitHub API returned HTTP {response.status}")
        try:
            data = json.loads(response.body)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise GitHubError("GitHub returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned an unexpected JSON shape")
        return data

    def collect_attempt(self, owner: str, repo: str, run_id: int, attempt: int) -> dict:
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        if run_id <= 0 or attempt <= 0:
            raise InputError("Run ID and attempt must be positive")
        prefix = f"/repos/{owner}/{repo}"
        repository = self._json(prefix)
        run = self._json(f"{prefix}/actions/runs/{run_id}")
        if repository.get("id") != run.get("repository", {}).get("id"):
            raise GitHubError("Run does not belong to requested repository")
        if run.get("id") != run_id or not isinstance(run.get("run_attempt"), int) or run["run_attempt"] < attempt:
            raise GitHubError("Run or attempt identity mismatch")
        jobs: list[dict] = []
        page = 1
        while True:
            payload = self._json(f"{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
            batch = payload.get("jobs")
            if not isinstance(batch, list):
                raise GitHubError("Invalid jobs response")
            jobs.extend(batch)
            if len(jobs) > MAX_JOBS:
                raise GitHubError("Attempt has too many jobs")
            if len(batch) < 100:
                break
            page += 1
        if not jobs:
            raise GitHubError("No jobs returned for attempt")
        result_jobs = []
        for job in jobs:
            if not isinstance(job, dict) or job.get("run_id") != run_id:
                raise GitHubError("Job run identity mismatch")
            job_id = job.get("id")
            if not isinstance(job_id, int) or job_id <= 0:
                raise GitHubError("Invalid GitHub job ID")
            if job.get("status") != "completed":
                raise GitHubError("Attempt has an unfinished job")
            conclusion = job.get("conclusion")
            if not isinstance(conclusion, str):
                raise GitHubError("Missing job conclusion")
            log = self._job_log(prefix, job_id) if conclusion == "failure" else ""
            result_jobs.append({"github_job_id": job_id, "name": job.get("name") or f"job-{job_id}",
                                "conclusion": conclusion, "log": log})
        # The run resource describes its current attempt; do not project that
        # conclusion backward onto an earlier rerun attempt.
        attempt_conclusion = run.get("conclusion") if run["run_attempt"] == attempt else None
        return {"repository_id": repository["id"], "github_run_id": run_id,
                "attempt_number": attempt, "conclusion": attempt_conclusion or "unknown",
                "jobs": result_jobs}

    def _job_log(self, prefix: str, job_id: int) -> str:
        response = self._api(f"{prefix}/actions/jobs/{job_id}/logs")
        if response.status == 200:
            body = response.body
        elif response.status in (301, 302, 303, 307, 308):
            location = next((value for key, value in response.headers.items()
                             if key.lower() == "location"), "")
            parsed = urllib.parse.urlparse(location)
            host = (parsed.hostname or "").lower()
            allowed = (host.endswith(".githubusercontent.com") or
                       host.endswith(".actions.githubusercontent.com") or
                       host.endswith(".blob.core.windows.net"))
            if parsed.scheme != "https" or not allowed or parsed.username or parsed.password:
                raise GitHubError("Unexpected log redirect host")
            # The signed redirect URL is fetched without the installation token.
            download = self._transport.request(location, {"User-Agent": "TraceRoot/0.1"}, MAX_LOG_BYTES)
            if download.status != 200:
                raise GitHubError(f"Log download returned HTTP {download.status}")
            body = download.body
        else:
            raise GitHubError(f"Job log unavailable: HTTP {response.status}")
        if len(body) > MAX_LOG_BYTES:
            raise GitHubError("Job log exceeds configured limit")
        try:
            return body.decode("utf-8")
        except UnicodeError as exc:
            raise GitHubError("Job log is not UTF-8 text") from exc
