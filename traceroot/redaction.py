"""Credential redaction and bounded input validation."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .errors import InputError


MAX_LOG_BYTES = 2_000_000
REDACTION_VERSION = "patterns-4"

_SECRET_NAMES = (r"(?:(?:access|auth)[_-]?token|token|[A-Za-z0-9]{0,20}(?:password|passwd)|passphrase|mysql_pwd"
                 r"|client[_-]?secret|secret|api[_-]?key|(?:shared[_-]?)?access[_-]?key|account[_-]?key"
                 r"|private[_-]?key)")
# A quoted value is a secret up to its closing quote, or to the end of the line if it has none.
_QUOTED = r""""(?:[^"\\\r\n]|\\.)+|'(?:[^'\\\r\n]|\\.)+"""

_KEY_MARKER = re.compile(r"-----(BEGIN|END) (?:[A-Z0-9]{1,20} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
# What follows a BEGIN marker in a log that was cut off before END.
_KEY_BODY = re.compile(
    r"(?:(?:\s|\\[rn])++(?:\d{4}-\d\d-\d\dT[\d:.]+Z )?"
    r"(?:(?:Proc-Type|DEK-Info|Version|Comment): [^\r\n]*+|[A-Za-z0-9+/=]{40,}+))*+")


def _keep_name(match: re.Match[str]) -> str:
    value = match.group(2)
    return match.group(1) + (value[0] if value[0] in "\"'" else "") + "[REDACTED]"


# Applied in order. Repeats are bounded because logs are untrusted: unbounded ones take minutes on a hostile line.
_SECRET_PATTERNS = (
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:(?:xox[abeoprs]|xapp)-[A-Za-z0-9-]{10,}|sk_(?:live|test)_[A-Za-z0-9]{16,}"
                r"|AIza[0-9A-Za-z_-]{35})\b"), "[REDACTED]"),
    # GitLab, Hugging Face, OpenAI, Anthropic, DigitalOcean, npm, PyPI
    (re.compile(r"\b(?:gl[a-z]{2,6}-[A-Za-z0-9_-]{20,}(?:\.[A-Za-z0-9_-]+)*|hf_[A-Za-z0-9]{30,}"
                r"|sk-(?:(?:proj|svcacct|admin|ant)-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{32,})"
                r"|do[opr]_v1_[A-Za-z0-9]{32,}|npm_[A-Za-z0-9]{36}|pypi-[A-Za-z0-9_-]{16,})"), "[REDACTED]"),
    (re.compile(r"(?i)(\bhooks\.slack\.com/(?:services|workflows|triggers)/)[^\s\"'<>]+"), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)\b(Authorization[\"']?\s*:\s*[\"']?(?:Bearer|Basic|Token)\s+)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:\b(?:Set-)?Cookie[\"']?[ \t]{0,10}:|--cookie[ =])[ \t]{0,10})[^\r\n=]{1,200}=[^\r\n]*"),
     r"\1[REDACTED]"),
    # An exception name after "test_bad_token:" is evidence, not a secret.
    (re.compile(rf"(?i)((?<![A-Za-z0-9]){_SECRET_NAMES}(?:[_-][A-Za-z0-9]{{1,40}}){{0,5}}[\"']?\s*[:=]{{1,3}}>?\s*)"
                rf"({_QUOTED}|(?![A-Za-z_.]*(?:Error|Exception|Warning)\b)[^\s,;\"']+)"), _keep_name),
    # "--token X"; the listed words mean the option is being discussed, not used.
    (re.compile(rf"(?i)((?<![\w-])--(?:[A-Za-z0-9]{{1,40}}[_-]){{0,4}}{_SECRET_NAMES}[ \t]+)"
                r"(?!(?:is|was|or|and|to|for|not|must|requires?|options?|flags?|arguments?|parameters?)\b)"
                rf"({_QUOTED}|[^\s\"'-][^\s\"']*)"), _keep_name),
    # "curl -u user:secret", but not "docker run -u 1000:1000" or "cygpath -u C:\x"
    (re.compile(r"((?<![\w-])(?:-u|--user)[ =][\"']?[^\s:\"']{1,100}:)(?![\\/]|\d+\b)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:token|access_token|api_key|sig|signature|X-Amz-Signature|X-Amz-Credential)=)[^&\s]+"),
     r"\1[REDACTED]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^\s/@:]*:[^\s/@]+@"), r"\1[REDACTED]@"),
)


def _redact_private_keys(text: str) -> str:
    """Remove key blocks in one pass over the markers, so repeated BEGIN lines cannot stall it."""
    markers = list(_KEY_MARKER.finditer(text))
    parts, done = [], 0
    for index, marker in enumerate(markers):
        if marker.group(1) == "END":
            continue
        following = markers[index + 1] if index + 1 < len(markers) else None
        if following and following.group(1) == "END":
            end = following.end()
        else:
            end = _KEY_BODY.match(text, marker.end(), following.start() if following else len(text)).end()
        parts += [text[done:marker.start()], "[REDACTED PRIVATE KEY]"]
        done = end
    return "".join(parts) + text[done:]


def redact(value: str) -> str:
    """Redact known credential shapes before any parser sees the content.

    Applies bounded text checks and pattern redaction across tokens, JWTs,
    authorization headers, cookies, command options, query parameters, URL userinfo, and private keys.
    """
    if not isinstance(value, str):
        raise InputError("Expected text evidence")
    if "\x00" in value or len(value.encode("utf-8")) > MAX_LOG_BYTES:
        raise InputError("Log contains NUL or exceeds the size limit")
    # Private keys first: the name=value rule would eat the BEGIN marker and leave the key body.
    result = _redact_private_keys(value)
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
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
