"""Read the committed scenario switch (scenario.txt at the repository root)."""

from __future__ import annotations

import os
from pathlib import Path

VALID = ("pass", "assertion", "traceback", "rerun", "multijob", "matrix")


def current() -> str:
    path = Path(__file__).resolve().parent.parent / "scenario.txt"
    value = path.read_text(encoding="utf-8").strip()
    if value not in VALID:
        raise SystemExit(f"scenario.txt must be one of {', '.join(VALID)}")
    return value


def run_attempt() -> int:
    raw = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    return int(raw) if raw.isdecimal() else 1
