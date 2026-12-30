"""Issue recurrence tracking and the benchmark's bounded model adapter."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Protocol

from .core import InputError, _connect, record_audit_event, redact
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
        data = self.complete(
            "Return JSON hypotheses only; cite redacted evidence only.", redacted_prompt)
        return json.loads(data["choices"][0]["message"]["content"])

    def complete(self, system: str, redacted_prompt: str, *,
                 max_completion_tokens: int | None = None) -> dict[str, Any]:
        """Run a JSON completion, retaining provider usage for evaluation."""
        resp = self._transport.post_json(
            "https://api.openai.com/v1/chat/completions",
            {"Authorization": f"Bearer {self.api_key}"},
            {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": redacted_prompt},
                ],
                **({"max_completion_tokens": max_completion_tokens}
                   if max_completion_tokens is not None else {}),
            },
        )
        if resp.status != 200:
            raise InputError(f"OpenAI API returned HTTP {resp.status}")
        return json.loads(resp.body)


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
