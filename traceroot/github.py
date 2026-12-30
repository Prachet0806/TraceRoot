"""Bounded GitHub Actions collector for the local P0 pipeline.

The caller supplies a short-lived installation token. This module never creates
GitHub App credentials and never sends that token to a log redirect host.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Protocol

from .core import InputError, MAX_LOG_BYTES
from .log_parser import FAILED_CONCLUSIONS


API_ROOT = "https://api.github.com"
MAX_JSON_BYTES = 2_000_000
MAX_JOBS = 500
MAX_ERROR_BODY_BYTES = 65_536
MAX_RATE_LIMIT_WAIT = 3_600
_SLUG = re.compile(r"^[A-Za-z0-9_.-]+$")


class GitHubError(RuntimeError):
    pass


class RateLimitError(GitHubError):
    def __init__(self, message: str, retry_after: int = 60) -> None:
        super().__init__(message)
        self.retry_after = max(1, retry_after)


class InstallationRevokedError(GitHubError):
    pass


class CredentialsRejectedError(InstallationRevokedError):
    """GitHub rejected the token (HTTP 401).

    An expired or rotated installation token produces the same 401 as a deleted
    installation, so callers must not treat this alone as observed revocation:
    refresh the token and retry. Revocation is observed through the
    ``installation`` webhook or a failed installation-token mint. It subclasses
    ``InstallationRevokedError`` so benchmark collection still stops on it.
    """


class ResponseLimitError(GitHubError):
    pass


class LogUnavailableError(GitHubError):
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
                    raise ResponseLimitError("GitHub response exceeds configured limit")
                return Response(response.status, body, dict(response.headers))
        except urllib.error.HTTPError as exc:
            # HTTPError exposes the 302 Location when redirects are disabled.
            # Error bodies are read only to classify the error, never logged.
            try:
                error_body = exc.read(MAX_ERROR_BODY_BYTES) if 400 <= exc.code < 600 else b""
            except (OSError, http.client.HTTPException):
                error_body = b""
            return Response(exc.code, error_body or b"", dict(exc.headers))
        except (urllib.error.URLError, http.client.HTTPException) as exc:
            raise GitHubError("GitHub request failed") from exc


class GitHubClient:
    def __init__(self, installation_token: str, transport: Transport | None = None, *,
                 allow_anonymous: bool = False) -> None:
        if (not installation_token and not allow_anonymous) or any(
                char in installation_token for char in "\r\n"):
            raise InputError("A valid GitHub token is required")
        self._token = installation_token
        self._transport = transport or UrlTransport()

    def _api(self, path: str) -> Response:
        response = self._transport.request(API_ROOT + path, {
            **({"Authorization": "Bearer " + self._token} if self._token else {}),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "TraceRoot/0.1",
        }, MAX_JSON_BYTES)
        return response

    def _json(self, path: str) -> dict:
        response = self._api(path)
        self._raise_access_error(response)
        if response.status != 200:
            raise GitHubError(f"GitHub API returned HTTP {response.status}")
        try:
            data = json.loads(response.body)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise GitHubError("GitHub returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned an unexpected JSON shape")
        return data

    @staticmethod
    def _error_message(response: Response) -> str:
        try:
            data = json.loads(response.body[:MAX_ERROR_BODY_BYTES]) if response.body else {}
        except (UnicodeError, ValueError):
            return ""
        message = data.get("message") if isinstance(data, dict) else None
        return message.casefold() if isinstance(message, str) else ""

    @staticmethod
    def _retry_after(headers: Mapping[str, str]) -> int:
        retry_raw = headers.get("retry-after", "")
        if retry_raw.isdecimal():
            return min(int(retry_raw), MAX_RATE_LIMIT_WAIT)
        reset_raw = headers.get("x-ratelimit-reset", "")
        if reset_raw.isdecimal():
            return min(max(1, int(reset_raw) - int(time.time()) + 1), MAX_RATE_LIMIT_WAIT)
        return 60

    @classmethod
    def _raise_access_error(cls, response: Response) -> None:
        headers = {k.lower(): v for k, v in response.headers.items()}
        message = cls._error_message(response) if response.status in (403, 429) else ""
        if response.status in (403, 429) and (
            headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
            or response.status == 429 or "rate limit" in message
        ):
            raise RateLimitError(f"GitHub rate limited: HTTP {response.status}",
                                 cls._retry_after(headers))
        if headers.get("x-github-installation-revoked") == "true" or (
                response.status == 403 and "installation" in message and "suspended" in message):
            raise InstallationRevokedError(f"GitHub installation suspended or revoked: HTTP {response.status}")
        if response.status == 401:
            raise CredentialsRejectedError("GitHub rejected the installation token: HTTP 401")

    def require_public_repository(self, owner: str, repo: str) -> dict:
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        repository = self._json(f"/repos/{owner}/{repo}")
        if repository.get("private") is not False or repository.get("visibility", "public") != "public":
            raise InputError("Benchmark collection requires a public GitHub repository")
        return repository

    def list_completed_runs(self, owner: str, repo: str, *, per_page: int = 30, page: int = 1) -> list[dict]:
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        payload = self._json(f"/repos/{owner}/{repo}/actions/runs?status=completed&per_page={min(per_page, 100)}&page={page}")
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list):
            raise GitHubError("Invalid workflow_runs response")
        return [r for r in runs if isinstance(r, dict)]

    def get_attempt_metadata(self, owner: str, repo: str, run_id: int, attempt: int) -> dict:
        """Identity-only view of one attempt for case recording; downloads no logs."""
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        if run_id <= 0 or attempt <= 0:
            raise InputError("Run ID and attempt must be positive")
        prefix = f"/repos/{owner}/{repo}"
        repository = self._json(prefix)
        run = self._json(f"{prefix}/actions/runs/{run_id}/attempts/{attempt}")
        jobs: list[dict] = []
        page = 1
        while True:
            payload = self._json(f"{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
            batch = payload.get("jobs")
            if not isinstance(batch, list):
                raise GitHubError("Invalid jobs response")
            jobs.extend(job for job in batch if isinstance(job, dict))
            if len(jobs) > MAX_JOBS:
                raise GitHubError("Attempt has too many jobs")
            if len(batch) < 100:
                break
            page += 1
        return {
            "repository_id": repository.get("id"),
            "run_repository_id": (run.get("repository") or {}).get("id"),
            "github_run_id": run.get("id"),
            "attempt_number": run.get("run_attempt"),
            "workflow_id": run.get("workflow_id"),
            "event": run.get("event"),
            "head_branch": run.get("head_branch"),
            "head_sha": run.get("head_sha"),
            "status": run.get("status"),
            "conclusion": run.get("conclusion"),
            "updated_at": run.get("updated_at"),
            "jobs": [{"github_job_id": job.get("id"), "run_id": job.get("run_id"),
                      "run_attempt": job.get("run_attempt"), "name": job.get("name"),
                      "status": job.get("status"), "conclusion": job.get("conclusion")}
                     for job in jobs],
        }

    def compare_commits(self, owner: str, repo: str, base_sha: str, head_sha: str) -> dict:
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        if not base_sha or not head_sha:
            return {"status": "UNKNOWN", "behind_by": None}
        try:
            data = self._json(f"/repos/{owner}/{repo}/compare/{urllib.parse.quote(base_sha, safe='')}...{urllib.parse.quote(head_sha, safe='')}")
        except GitHubError:
            return {"status": "UNKNOWN", "behind_by": None}
        status = data.get("status")
        if status == "ahead" and isinstance(data.get("ahead_by"), int) and data["ahead_by"] > 0:
            return {"status": "BEHIND", "behind_by": data["ahead_by"]}
        if status in ("identical", "behind", "diverged"):
            return {"status": status.upper(), "behind_by": data.get("behind_by")}
        return {"status": "UNKNOWN", "behind_by": None}

    def collect_attempt(self, owner: str, repo: str, run_id: int, attempt: int, *,
                        public_benchmark: bool = False) -> dict:
        if not _SLUG.fullmatch(owner) or not _SLUG.fullmatch(repo):
            raise InputError("Invalid repository owner or name")
        if run_id <= 0 or attempt <= 0:
            raise InputError("Run ID and attempt must be positive")
        prefix = f"/repos/{owner}/{repo}"
        repository = (self.require_public_repository(owner, repo) if public_benchmark
                      else self._json(prefix))
        run = self._json(f"{prefix}/actions/runs/{run_id}/attempts/{attempt}")
        if repository.get("id") != run.get("repository", {}).get("id"):
            raise GitHubError("Run does not belong to requested repository")
        if run.get("id") != run_id or run.get("run_attempt") != attempt:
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
            log = ""
            log_status = "NOT_REQUESTED"
            unavailable_reason = None
            if conclusion in FAILED_CONCLUSIONS:
                try:
                    log = self._job_log(prefix, job_id)
                    if "\x00" in log:
                        log, log_status, unavailable_reason = "", "UNAVAILABLE", "Job log contains NUL bytes"
                    else:
                        log_status = "AVAILABLE" if log else "EMPTY"
                except (LogUnavailableError, ResponseLimitError) as exc:
                    # Missing, expired, oversized or undecodable logs are a typed evidence state, not a
                    # collection failure: the attempt is still reported, as INCONCLUSIVE with the gap listed.
                    # Transient errors (5xx, rate limits, auth) are not caught here and still retry.
                    log_status, unavailable_reason = "UNAVAILABLE", str(exc)[:200]
            check_run_id = None
            check_run_url = job.get("check_run_url")
            if isinstance(check_run_url, str) and check_run_url.rstrip("/").split("/")[-1].isdecimal():
                check_run_id = int(check_run_url.rstrip("/").split("/")[-1])
            job_entry: dict = {
                "github_job_id": job_id,
                "name": job.get("name") or f"job-{job_id}",
                "conclusion": conclusion,
                "log": log,
            }
            if check_run_id is not None:
                job_entry["check_run_id"] = check_run_id
            if isinstance(job.get("runner_name"), str):
                job_entry["runner_name"] = job["runner_name"]
            if public_benchmark or conclusion in FAILED_CONCLUSIONS:
                job_entry["log_status"] = log_status
            if unavailable_reason:
                job_entry["log_unavailable_reason"] = unavailable_reason
            if public_benchmark:
                for field in ("started_at", "completed_at"):
                    if isinstance(job.get(field), str):
                        job_entry[field] = job[field]
            steps = job.get("steps")
            if isinstance(steps, list):
                job_entry["steps"] = [
                    {key: step[key] for key in ("number", "name", "conclusion", "started_at",
                                                "completed_at") if key in step}
                    for step in steps if isinstance(step, dict)
                ]
            result_jobs.append(job_entry)
        out: dict = {"repository_id": repository["id"], "github_run_id": run_id,
                     "attempt_number": attempt, "conclusion": run.get("conclusion") or "unknown",
                     "jobs": result_jobs}
        if isinstance(run.get("workflow_id"), int):
            out["workflow_id"] = run["workflow_id"]
        if isinstance(run.get("event"), str):
            out["event_type"] = run["event"]
        if isinstance(run.get("head_branch"), str):
            out["branch"] = run["head_branch"]
        if isinstance(run.get("head_sha"), str):
            out["head_sha"] = run["head_sha"]
        if public_benchmark:
            completion = [job.get("completed_at") for job in result_jobs]
            if all(completion):
                try:
                    timestamps = [datetime.fromisoformat(value) for value in completion]
                    if all(value.tzinfo is not None for value in timestamps):
                        out["completed_at_epoch"] = int(max(timestamps).timestamp())
                except (ValueError, OverflowError):
                    pass
        return out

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
            if download.status in (404, 410):
                raise LogUnavailableError(f"Log download returned HTTP {download.status}")
            if download.status != 200:
                raise GitHubError(f"Log download returned HTTP {download.status}")
            body = download.body
        else:
            if response.status in (404, 410):
                raise LogUnavailableError(f"Job log unavailable: HTTP {response.status}")
            self._raise_access_error(response)
            raise GitHubError(f"Job log unavailable: HTTP {response.status}")
        if len(body) > MAX_LOG_BYTES:
            raise LogUnavailableError("Job log exceeds configured limit")
        try:
            return body.decode("utf-8")
        except UnicodeError as exc:
            raise LogUnavailableError("Job log is not UTF-8 text") from exc
