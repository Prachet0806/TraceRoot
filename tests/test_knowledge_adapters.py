"""Tests for OpenAIModelAdapter."""
from __future__ import annotations

import json
import unittest
from typing import Any, Mapping

from traceroot.core import InputError
from traceroot.github import Response
from traceroot.knowledge import OpenAIModelAdapter


class _FakeModelTransport:
    """Returns the pre-canned response body for every POST."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self._status = status
        self._body = body

    def post_json(self, url: str, headers: Mapping[str, str], payload: dict[str, Any],
                  timeout: int = 20) -> Response:
        return Response(self._status, json.dumps(self._body).encode("utf-8"), {})


class ModelAdapterTests(unittest.TestCase):

    # ── OpenAI ────────────────────────────────────────────────────────────────

    def test_openai_adapter_parses_valid_response(self) -> None:
        """OpenAIModelAdapter extracts content from a canonical chat completion response."""
        fake_body = {
            "choices": [{
                "message": {"role": "assistant", "content": '{"analysis": "complete"}'},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
        adapter = OpenAIModelAdapter(
            api_key="sk-fake",
            model="gpt-4o-mini",
            transport=_FakeModelTransport(200, fake_body),
        )
        result = adapter("What failed?")
        self.assertIsInstance(result, dict)
        self.assertEqual(result.get("analysis"), "complete")

    def test_openai_adapter_raises_on_non_200(self) -> None:
        """OpenAIModelAdapter raises InputError on API error status."""
        adapter = OpenAIModelAdapter(
            api_key="sk-fake",
            model="gpt-4o",
            transport=_FakeModelTransport(401, {"error": {"message": "Unauthorized"}}),
        )
        with self.assertRaises(InputError):
            adapter("test")


if __name__ == "__main__":
    unittest.main()
