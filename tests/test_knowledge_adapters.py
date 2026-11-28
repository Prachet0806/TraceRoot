"""Tests for GeminiModelAdapter, OpenAIModelAdapter, and configured_model_adapter."""
from __future__ import annotations

import json
import os
import unittest
from typing import Any, Mapping

from traceroot.core import InputError
from traceroot.github import Response
from traceroot.knowledge import (
    GeminiModelAdapter,
    OpenAIModelAdapter,
    configured_model_adapter,
)


class _FakeModelTransport:
    """Returns the pre-canned response body for every POST."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self._status = status
        self._body = body

    def post_json(self, url: str, headers: Mapping[str, str], payload: dict[str, Any],
                  timeout: int = 20) -> Response:
        return Response(self._status, json.dumps(self._body).encode("utf-8"), {})


class ModelAdapterTests(unittest.TestCase):

    # ── Gemini ────────────────────────────────────────────────────────────────

    def test_gemini_adapter_parses_valid_response(self) -> None:
        """GeminiModelAdapter extracts text from a canonical generateContent response."""
        # Adapter returns parsed JSON dict; text must be valid JSON.
        fake_body = {
            "candidates": [{
                "content": {
                    "parts": [{"text": '{"issue_key": "TEST-1"}'}],
                    "role": "model",
                }
            }]
        }
        adapter = GeminiModelAdapter(
            api_key="fake_key",
            model="gemini-2.0-flash",
            transport=_FakeModelTransport(200, fake_body),
        )
        result = adapter("Describe this failure")
        self.assertIsInstance(result, dict)
        self.assertEqual(result.get("issue_key"), "TEST-1")

    def test_gemini_adapter_raises_on_non_200(self) -> None:
        """GeminiModelAdapter raises InputError when the API returns an error status."""
        adapter = GeminiModelAdapter(
            api_key="fake_key",
            model="gemini-2.0-flash",
            transport=_FakeModelTransport(429, {"error": {"message": "quota"}}),
        )
        with self.assertRaises(InputError):
            adapter("test")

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

    # ── configured_model_adapter ──────────────────────────────────────────────

    def test_configured_adapter_raises_without_env_vars(self) -> None:
        """configured_model_adapter raises InputError when no provider is configured."""
        env_backup = {k: os.environ.pop(k, None) for k in
                      ("TRACEROOT_MODEL_PROVIDER", "TRACEROOT_MODEL_API_KEY", "TRACEROOT_MODEL_NAME")}
        try:
            with self.assertRaises(InputError):
                configured_model_adapter()
        finally:
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v

    def test_configured_adapter_gemini_from_env(self) -> None:
        """configured_model_adapter returns GeminiModelAdapter when provider=gemini."""
        env_backup = {k: os.environ.pop(k, None) for k in
                      ("TRACEROOT_MODEL_PROVIDER", "TRACEROOT_MODEL_API_KEY", "TRACEROOT_MODEL_NAME")}
        try:
            os.environ["TRACEROOT_MODEL_PROVIDER"] = "gemini"
            os.environ["TRACEROOT_MODEL_API_KEY"] = "fake_key"
            os.environ["TRACEROOT_MODEL_NAME"] = "gemini-2.0-flash"
            adapter = configured_model_adapter()
            self.assertIsInstance(adapter, GeminiModelAdapter)
        finally:
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)

    def test_configured_adapter_openai_from_env(self) -> None:
        """configured_model_adapter returns OpenAIModelAdapter when provider=openai."""
        env_backup = {k: os.environ.pop(k, None) for k in
                      ("TRACEROOT_MODEL_PROVIDER", "TRACEROOT_MODEL_API_KEY", "TRACEROOT_MODEL_NAME")}
        try:
            os.environ["TRACEROOT_MODEL_PROVIDER"] = "openai"
            os.environ["TRACEROOT_MODEL_API_KEY"] = "sk-fake"
            os.environ["TRACEROOT_MODEL_NAME"] = "gpt-4o-mini"
            adapter = configured_model_adapter()
            self.assertIsInstance(adapter, OpenAIModelAdapter)
        finally:
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
