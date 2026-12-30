"""Credential redaction and bounded input validation."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .errors import InputError


MAX_LOG_BYTES = 2_000_000
REDACTION_VERSION = "patterns-3"

_SECRET_NAMES = (r"(?:(?:access|auth)[_-]?token|token|password|passwd|client[_-]?secret|secret"
                 r"|api[_-]?key|access[_-]?key|private[_-]?key)")

_SECRET_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:xox[baprs]-[A-Za-z0-9-]{10,}|sk_(?:live|test)_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{35})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?im)\b(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)[^\s,;]+"),
    # Repeats are bounded because logs are untrusted: unbounded ones take minutes on a hostile line.
    # An exception name after "test_bad_token:" is evidence, not a secret.
    re.compile(rf"(?i)((?<![A-Za-z0-9]){_SECRET_NAMES}(?:[_-][A-Za-z0-9]{{1,40}}){{0,5}}[\"']?\s*[:=]\s*[\"']?)"
               r"(?![A-Za-z_.]*(?:Error|Exception|Warning)\b)[^\s,;\"']+"),
    re.compile(r"(?i)([?&](?:token|access_token|api_key|sig|signature|X-Amz-Signature|X-Amz-Credential)=)[^&\s]+"),
    re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^\s/@:]*:[^\s/@]+@"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
    re.compile(r"\b(?:npm_[A-Za-z0-9]{36}|pypi-[A-Za-z0-9_-]{16,})"),
)


def redact(value: str) -> str:
    """Redact known credential shapes before any parser sees the content.

    Applies bounded text checks and pattern redaction across tokens, JWTs,
    authorization headers, query parameters, URL userinfo, and private keys.
    """
    if not isinstance(value, str):
        raise InputError("Expected text evidence")
    if "\x00" in value or len(value.encode("utf-8")) > MAX_LOG_BYTES:
        raise InputError("Log contains NUL or exceeds the size limit")
    # Private keys first: the name=value rule would eat the BEGIN marker and leave the key body.
    result = _SECRET_PATTERNS[8].sub("[REDACTED PRIVATE KEY]", value)
    result = _SECRET_PATTERNS[0].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[1].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[2].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[3].sub("[REDACTED_JWT]", result)
    result = _SECRET_PATTERNS[4].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[5].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[6].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[7].sub(lambda m: m.group(1) + "[REDACTED]@", result)
    result = _SECRET_PATTERNS[9].sub("[REDACTED]", result)
    return result


def redact_structure(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact nested structured metadata (dicts, lists, strings)."""
    if _depth > 20:
        raise InputError("Structured metadata exceeds nesting limit")
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(str(k)): redact_structure(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_structure(item, _depth=_depth + 1) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InputError(f"{key} must be a positive integer")
    return value


def _require_text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise InputError(f"{key} must be nonempty text of at most 500 characters")
    return redact(value)
