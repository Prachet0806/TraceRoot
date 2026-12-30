"""Opt-in fault injection for the Phase 2 controlled run matrix (staging only).

``TRACEROOT_PHASE2_FAULT=rate_limit_once:SECONDS`` makes the first run lookup
(``GET /repos/O/R/actions/runs/RUN_ID/attempts/N``, the second request of an
attempt collection) of the worker process answer like a primary rate limit (HTTP 403,
``X-RateLimit-Remaining: 0``, reset SECONDS from now). The worker then requeues
the attempt and retries after the reset. Unset in every other environment.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Callable, Mapping

from .core import InputError
from .github import GitHubClient, Response, UrlTransport

ENV = "TRACEROOT_PHASE2_FAULT"
_RUN_LOOKUP = re.compile(r"^https://api\.github\.com/repos/[^/]+/[^/]+/actions/runs/\d+/attempts/\d+$")


class RateLimitOnceTransport:
    def __init__(self, inner: Any, seconds: int) -> None:
        self.inner = inner
        self.seconds = seconds
        self._fired = False
        self._lock = threading.Lock()

    def request(self, url: str, headers: Mapping[str, str], limit: int) -> Response:
        with self._lock:
            # Reconciliation listings never match, so a reconcile scan cannot consume the fault.
            fire = not self._fired and bool(_RUN_LOOKUP.match(url))
            self._fired = self._fired or fire
        if fire:
            return Response(403, b'{"message":"API rate limit exceeded (TraceRoot Phase 2 fault injection)"}',
                            {"X-RateLimit-Remaining": "0",
                             "X-RateLimit-Reset": str(int(time.time()) + self.seconds)})
        return self.inner.request(url, headers, limit)


def configured_client_factory(environ: Mapping[str, str] | None = None
                              ) -> tuple[Callable[[str], Any], str | None]:
    """Return (client_factory, description of the active fault or None)."""
    raw = (environ if environ is not None else os.environ).get(ENV, "").strip()
    if not raw:
        return GitHubClient, None
    kind, _, value = raw.partition(":")
    if kind != "rate_limit_once" or not value.isdecimal() or not 1 <= int(value) <= 3600:
        raise InputError(f"{ENV} must be rate_limit_once:SECONDS (1-3600)")
    transport = RateLimitOnceTransport(UrlTransport(), int(value))
    return (lambda token: GitHubClient(token, transport)), raw
