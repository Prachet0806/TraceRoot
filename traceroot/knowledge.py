"""Issue recurrence tracking and bounded, opt-in model gateway."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from .core import ConflictError, InputError, _connect, _digest, record_audit_event, redact
from .github import Response, _NoRedirect


MAX_MODEL_RESPONSE_BYTES = 250_000


class ModelTransport(Protocol):
    def post_json(self, url: str, headers: Mapping[str, str], payload: dict[str, Any],
                  timeout: int = 20) -> Response: ...


class UrlModelTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)

    def post_json(self, url: str, headers: Mapping[str, str], payload: dict[str, Any],
                  timeout: int = 20) -> Response:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", **dict(headers)},
        )
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read(MAX_MODEL_RESPONSE_BYTES + 1)
                if len(raw) > MAX_MODEL_RESPONSE_BYTES:
                    raise InputError("Model response exceeds size limit")
                return Response(resp.status, raw, dict(resp.headers))
        except urllib.error.HTTPError as exc:
            return Response(exc.code, b"", dict(exc.headers))
        except urllib.error.URLError as exc:
            raise InputError("Model provider request failed") from exc


class GeminiModelAdapter:
    """Bounded Gemini generateContent adapter returning structured hypothesis JSON."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash",
                 transport: ModelTransport | None = None) -> None:
        if not api_key or "\n" in api_key or "\r" in api_key:
            raise InputError("Gemini API key is required")
        self.api_key = api_key
        self.model = model
        self._transport = transport or UrlModelTransport()

    def __call__(self, redacted_prompt: str) -> dict[str, Any]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        resp = self._transport.post_json(
            url,
            {"x-goog-api-key": self.api_key},
            {
                "contents": [{"parts": [{"text": redacted_prompt}]}],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
            },
        )
        if resp.status != 200:
            raise InputError(f"Gemini API returned HTTP {resp.status}")
        data = json.loads(resp.body)
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)


class OpenAIModelAdapter:
    """Bounded OpenAI Chat Completions adapter returning structured hypothesis JSON."""

    def __init__(self, api_key: str, model: str = "gpt-4o-mini",
                 transport: ModelTransport | None = None) -> None:
        if not api_key or "\n" in api_key or "\r" in api_key:
            raise InputError("OpenAI API key is required")
        self.api_key = api_key
        self.model = model
        self._transport = transport or UrlModelTransport()

    def __call__(self, redacted_prompt: str) -> dict[str, Any]:
        resp = self._transport.post_json(
            "https://api.openai.com/v1/chat/completions",
            {"Authorization": f"Bearer {self.api_key}"},
            {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Return JSON hypotheses only; cite redacted evidence only."},
                    {"role": "user", "content": redacted_prompt},
                ],
            },
        )
        if resp.status != 200:
            raise InputError(f"OpenAI API returned HTTP {resp.status}")
        data = json.loads(resp.body)
        text = data["choices"][0]["message"]["content"]
        return json.loads(text)


def configured_model_adapter(transport: ModelTransport | None = None) -> Callable[[str], dict[str, Any]]:
    provider = os.environ.get("TRACEROOT_MODEL_PROVIDER", "").lower()
    api_key = os.environ.get("TRACEROOT_MODEL_API_KEY", "")
    model_name = os.environ.get("TRACEROOT_MODEL_NAME", "")
    if provider == "gemini":
        return GeminiModelAdapter(api_key, model=model_name or "gemini-2.5-flash", transport=transport)
    if provider == "openai":
        return OpenAIModelAdapter(api_key, model=model_name or "gpt-4o-mini", transport=transport)
    raise InputError("Unsupported or unconfigured TRACEROOT_MODEL_PROVIDER")


ALLOWED_MODEL_TOOLS = frozenset({"get_redacted_observation", "get_baseline_summary", "get_cited_lines"})


def create_issue(db_path: str | Path, repository_id: int, title: str,
                 group_id: str | None = None,
                 matching_rule_version: str = "fp-1") -> dict[str, Any]:
    """Create a repository-scoped Issue and optional CANDIDATE group mapping."""
    now = int(time.time())
    clean_title = redact(title).strip()[:300]
    if not clean_title:
        raise InputError("Issue title is required")
    issue_id = str(uuid.uuid4())
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO issue VALUES (?,?,?,?,?)",
                     (issue_id, repository_id, clean_title, "OPEN", now))
        mapping_id = None
        if group_id is not None:
            grp = conn.execute("SELECT repository_id FROM correlated_group WHERE id=?",
                               (group_id,)).fetchone()
            if grp is None or grp["repository_id"] != repository_id:
                raise InputError("CorrelatedGroup not found in repository")
            mapping_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO issue_cluster_mapping
                (id, issue_id, group_id, review_state, matching_rule_version, created_at)
                VALUES (?,?,?,'CANDIDATE',?,?)""",
                (mapping_id, issue_id, group_id, matching_rule_version, now))
        record_audit_event(conn, repository_id, "ISSUE_CREATED", "maintainer", issue_id,
                           {"group_id": group_id})
        return {"issue_id": issue_id, "mapping_id": mapping_id, "review_state": "CANDIDATE" if mapping_id else None}


def review_issue_mapping(db_path: str | Path, mapping_id: str, review_state: str,
                         reviewer_user_id: int) -> dict[str, Any]:
    if review_state not in {"CANDIDATE", "CONFIRMED", "REJECTED"}:
        raise InputError("Invalid review_state")
    with closing(_connect(db_path)) as conn, conn:
        row = conn.execute("""SELECT m.id, i.repository_id FROM issue_cluster_mapping m
            JOIN issue i ON i.id=m.issue_id WHERE m.id=?""", (mapping_id,)).fetchone()
        if row is None:
            raise InputError("IssueClusterMapping not found")
        conn.execute("UPDATE issue_cluster_mapping SET review_state=?, reviewed_by=? WHERE id=?",
                     (review_state, reviewer_user_id, mapping_id))
        record_audit_event(conn, row["repository_id"], "ISSUE_MAPPING_REVIEWED",
                           str(reviewer_user_id), mapping_id, {"review_state": review_state})
        return {"mapping_id": mapping_id, "review_state": review_state}


def invoke_bounded_model(db_path: str | Path, repository_id: int, prompt_context: str,
                         model_fn: Callable[[str], dict[str, Any]], *,
                         diagnosis_id: str | None = None,
                         requested_tools: list[str] | None = None) -> dict[str, Any]:
    """Invoke a read-only hypothesis model only when tenant opt-in and budget permit."""
    if requested_tools:
        disallowed = set(requested_tools) - ALLOWED_MODEL_TOOLS
        if disallowed:
            raise InputError(f"Disallowed model tools: {sorted(disallowed)}")
    redacted_prompt = redact(prompt_context)
    prompt_hash = _digest(redacted_prompt)
    now = int(time.time())
    inv_id = str(uuid.uuid4())

    with closing(_connect(db_path)) as conn, conn:
        repo = conn.execute("SELECT model_opt_in, installation_status FROM repository WHERE github_repo_id=?",
                            (repository_id,)).fetchone()
        if repo is None or not repo["model_opt_in"]:
            raise InputError("Model processing is disabled by tenant policy")
        if repo["installation_status"] != "ACTIVE":
            raise ConflictError("Installation is not active")
        conn.execute("INSERT OR IGNORE INTO model_budget (repository_id) VALUES (?)", (repository_id,))
        budget = conn.execute("SELECT max_calls, used_calls, reserved_calls FROM model_budget WHERE repository_id=?",
                              (repository_id,)).fetchone()
        if budget["used_calls"] + budget["reserved_calls"] >= budget["max_calls"]:
            raise ConflictError("Model budget exhausted")
        conn.execute("UPDATE model_budget SET reserved_calls=reserved_calls+1 WHERE repository_id=?",
                     (repository_id,))
        conn.execute("""INSERT INTO model_invocation (id, repository_id, diagnosis_id, status, prompt_hash, created_at)
            VALUES (?,?,?,'RESERVED',?,?)""", (inv_id, repository_id, diagnosis_id, prompt_hash, now))

    try:
        raw_response = model_fn(redacted_prompt)
        sanitized = json.loads(redact(json.dumps(raw_response, sort_keys=True)))
    except Exception:
        with closing(_connect(db_path)) as conn, conn:
            conn.execute("UPDATE model_budget SET reserved_calls=MAX(0, reserved_calls-1), used_calls=used_calls+1 WHERE repository_id=?",
                         (repository_id,))
            conn.execute("UPDATE model_invocation SET status='OUTCOME_UNKNOWN' WHERE id=?", (inv_id,))
        return {"invocation_id": inv_id, "status": "OUTCOME_UNKNOWN", "hypotheses": []}

    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE model_budget SET reserved_calls=MAX(0, reserved_calls-1), used_calls=used_calls+1 WHERE repository_id=?",
                     (repository_id,))
        conn.execute("UPDATE model_invocation SET status='COMPLETED', response_json=? WHERE id=?",
                     (json.dumps(sanitized, sort_keys=True), inv_id))
    return {"invocation_id": inv_id, "status": "COMPLETED", "hypotheses": sanitized}
