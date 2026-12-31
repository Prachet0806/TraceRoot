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
            f"glpat-{SECRET}abcdefg", "hf_" + SECRET + "a" * 21, f"sk-proj-{SECRET}abcdefg", "sk-" + SECRET + "a" * 35,
            f"sk-ant-api03-{SECRET}abcdefg", "dop_v1_" + SECRET + "0" * 51,
            f"https://hooks.slack.com/services/T000/B000/{SECRET}", f"AccountKey={SECRET}==;EndpointSuffix=x",
            f"PGPASSWORD={SECRET} psql", f"mysql --password {SECRET}", f"x --registry-token '{SECRET}'",
            f"Cookie: a=1; session={SECRET}", f"Set-Cookie: sid={SECRET}; Path=/", f"curl --cookie sid={SECRET}",
            f'password="first {SECRET} last"', f"password: 'first {SECRET}", f'"token": "a\\"{SECRET}"',
            f"password == 'first {SECRET}'", f"curl -u user:{SECRET} https://x",
            f'"Authorization": "Bearer {SECRET}"',
        ):
            with self.subTest(text):
                cleaned = redact(text)
                self.assertNotIn(SECRET, cleaned)
                self.assertEqual(redact(cleaned), cleaned)

    def test_named_private_key_body_is_removed(self):
        pem = f"-----BEGIN RSA PRIVATE KEY-----\n{SECRET}\n-----END RSA PRIVATE KEY-----"
        for text in (pem, f"SSH_PRIVATE_KEY={pem}", f'"private_key": "{pem}"'):
            self.assertNotIn(SECRET, redact(text))
        for kind in ("ENCRYPTED PRIVATE KEY", "PGP PRIVATE KEY BLOCK"):
            self.assertNotIn(SECRET, redact(f"-----BEGIN {kind}-----\n{SECRET}\n-----END {kind}-----"))

    def test_key_without_end_loses_its_body_but_not_the_evidence_after_it(self):
        body = (SECRET + "A" * 51 + "\n") * 3
        for text in (body, "".join(f"2026-01-01T00:00:00.0Z {line}\n" for line in body.split())):
            cleaned = redact(f"-----BEGIN PRIVATE KEY-----\n{text}ValueError: bad key\n")
            self.assertEqual(cleaned, "[REDACTED PRIVATE KEY]\nValueError: bad key\n")

    def test_failure_evidence_survives(self):
        for text in (
            "FAILED tests/test_token.py::test_password - AssertionError",
            "test_invalid_token: AssertionError: expected 1", "src/api-key.ts:3:5 - error TS2304: x",
            "SyntaxError: Unexpected token '}'", "max_tokens=5", "Run pypa/gh-action-pypi-publish",
            "https://example.com:8080/a@b",
            "docker run -u 1000:1000 image", 'cygpath -u "D:\\a\\b"', "the --token option is required",
            "docker login --password-stdin ghcr.io", "Cookie: missing", "task-" + "a" * 40,
        ):
            self.assertEqual(redact(text), text)

    def test_hostile_lines_stay_fast(self):
        for unit in ("a_", "a-", "a+", "token_a_", "token ", "a://", 'token="', "--a-", "cookie: ", "-u a:",
                     "-----BEGIN PRIVATE KEY-----\n"):
            with self.subTest(unit):
                start = time.perf_counter()
                redact(unit * (200_000 // len(unit)))
                self.assertLess(time.perf_counter() - start, 5)


if __name__ == "__main__":
    unittest.main()
