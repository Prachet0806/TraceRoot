from __future__ import annotations

import time
import unittest

from traceroot.redaction import redact

SECRET = "s3cr3tVALUE99"


class RedactionTests(unittest.TestCase):
    def test_secret_shapes_are_removed(self):
        for text in (
            f"DB_PASSWORD={SECRET}", f"AWS_SECRET_ACCESS_KEY={SECRET}", f"SECRET_KEY: {SECRET}",
            f'"token": "{SECRET}"', f"CLIENT_SECRET: '{SECRET}'", f"accessToken={SECRET}",
            f"clientSecret={SECRET}", f"//registry.npmjs.org/:_authToken={SECRET}", f"X-Api-Key: {SECRET}",
            f"postgres://user:{SECRET}@db/app", f"redis://:{SECRET}@cache", f"https://user:{SECRET}@host",
            "npm_" + SECRET + "a" * 23, f"pypi-{SECRET}abcdef",
        ):
            with self.subTest(text):
                cleaned = redact(text)
                self.assertNotIn(SECRET, cleaned)
                self.assertEqual(redact(cleaned), cleaned)

    def test_named_private_key_body_is_removed(self):
        pem = f"-----BEGIN RSA PRIVATE KEY-----\n{SECRET}\n-----END RSA PRIVATE KEY-----"
        for text in (pem, f"SSH_PRIVATE_KEY={pem}", f'"private_key": "{pem}"'):
            self.assertNotIn(SECRET, redact(text))

    def test_failure_evidence_survives(self):
        for text in (
            "FAILED tests/test_token.py::test_password - AssertionError",
            "test_invalid_token: AssertionError: expected 1", "src/api-key.ts:3:5 - error TS2304: x",
            "SyntaxError: Unexpected token '}'", "max_tokens=5", "Run pypa/gh-action-pypi-publish",
            "https://example.com:8080/a@b",
        ):
            self.assertEqual(redact(text), text)

    def test_hostile_lines_stay_fast(self):
        for unit in ("a_", "a-", "a+", "token_a_", "token ", "a://"):
            with self.subTest(unit):
                start = time.perf_counter()
                redact(unit * (200_000 // len(unit)))
                self.assertLess(time.perf_counter() - start, 5)


if __name__ == "__main__":
    unittest.main()
