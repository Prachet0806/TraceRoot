"""Link a runner step, an actionable diagnostic, and a terminal failure signal."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .log_parser import _clean
from .tool_errors import ends_step

VERSION = "step-links-3"

_START = re.compile(r"##\[group\]Run (.{1,240})")
_EXIT = re.compile(r"##\[error\]Process completed with exit code ([1-9]\d*)\.?")
_FAILED = re.compile(r"##\[end-action\b[^\]]*\b(?:outcome|conclusion)=failure(?:;|\s|\])")
_DIAGNOSTIC = re.compile(r"(?:##\[error\]|::error(?: [^:]*)?::|(?:fatal|error):\s+)(.{1,500})", re.I)
_CONSTRAINT = re.compile(
    r"\b(?:must (?:be|have|contain)|should (?:be|have)|(?:is|are) required|"
    r"cannot be empty|incompatible (?:with|type)|expected .{1,160}(?:got|found|received|but)|"
    r"requires .{1,180}|was not found for .{1,100}|is outside .{1,100}|"
    r"no such file or directory|permission denied|access denied|"
    r"please (?:add|remove|update|set|configure|include) .{1,160})\b", re.I
)
_OPAQUE = re.compile(
    r"\b(?:HTTP\s*(?:[45]\d\d|error)|(?:gateway|request|connection)\s+tim(?:e|ed)\s*out|"
    r"artifact (?:was )?not found|process (?:completed|failed)|exit (?:status|code)|"
    r"some of the required.{0,50}jobs failed|unknown error|see (?:the )?logs)\b", re.I
)
_REQUEST = re.compile(r"^please\b", re.I)
_TIMESTAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z) (.*)$")
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z")
_EXPLICIT_CONSTRAINT = re.compile(
    r"\b(?:must (?:be|have|contain|match|start|end)|"
    r"(?:is|are) missing (?:a |an |the )?(?:required )?[\w -]{2,100})\b", re.I
)


@dataclass(frozen=True)
class FailedStep:
    command: str
    start: int
    diagnostic: str
    diagnostic_start: int
    terminal: int


@dataclass(frozen=True)
class TimedDiagnostic:
    step_name: str
    step_line: int
    log_line: int
    detail: str


def _time(value: Any) -> tuple[datetime, timedelta] | None:
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    digits = len(value.partition(".")[2].removesuffix("Z"))
    return moment, timedelta(microseconds=10 ** max(0, 6 - digits))


def normalize_steps(value: Any) -> list[dict]:
    """Keep only bounded runner-supplied identity, outcome and timing."""
    if not isinstance(value, list) or not 1 <= len(value) <= 250:
        return []
    result = []
    seen = set()
    for step in value:
        if not isinstance(step, dict):
            return []
        number, name, outcome = (step.get(key) for key in ("number", "name", "conclusion"))
        if (type(number) is not int or number < 1 or number in seen
                or not isinstance(name, str) or not 1 <= len(name) <= 240
                or not isinstance(outcome, str) or not outcome or len(outcome) > 32):
            return []
        seen.add(number)
        result.append({"number": number, "name": name, "conclusion": outcome,
                       **{key: step[key] for key in ("started_at", "completed_at") if _time(step.get(key))}})
    return sorted(result, key=lambda step: step["number"])


def link_timed_diagnostic(log: str, steps: list[dict]) -> TimedDiagnostic | None:
    """Use only lines inside one step even at the API's timestamp precision."""
    failures = [(i, step) for i, step in enumerate(steps, 1) if step["conclusion"] == "failure"]
    if len(failures) != 1 or any(step["conclusion"] not in {"success", "failure", "skipped", "neutral"}
                                for step in steps):
        return None
    index, failed = failures[0]
    windows = {}
    for step in steps:
        first, last = _time(step.get("started_at")), _time(step.get("completed_at"))
        if first is None or last is None:
            if step["conclusion"] == "skipped" and first is None and last is None:
                continue
            return None
        start, start_resolution = first
        end, end_resolution = last
        if end < start:
            return None
        try:
            windows[step["number"]] = (start, start + start_resolution, end, end + end_resolution)
        except OverflowError:
            return None
    _, first_safe, last_safe, _ = windows[failed["number"]]
    competing = [(start, end) for key, (start, _, _, end) in windows.items() if key != failed["number"]]
    candidates: dict[str, int] = {}
    preamble = False
    for number, raw in enumerate(log.splitlines(), 1):
        raw = raw.lstrip("\ufeff")
        stamp = _TIMESTAMP.fullmatch(raw)
        line = _clean(stamp[2] if stamp else raw)
        if line.startswith("##[group]Run "):
            preamble = True
        elif line == "##[endgroup]":
            preamble = False
        if preamble:
            continue
        if not stamp or stamp[2][:1].isspace() or stamp[2].startswith(("[command]", "##[command]", "\x1b[36;1m")):
            continue
        moment = _time(stamp[1])
        if not moment or not first_safe <= moment[0] < last_safe:
            continue
        at = moment[0]
        if any(start <= at < end for start, end in competing):
            continue
        marked = _DIAGNOSTIC.fullmatch(line)
        detail = marked[1].strip() if marked else line
        if marked and _OPAQUE.search(detail) and not (_EXIT.fullmatch(line) or _FAILED.match(line)):
            return None
        if (not _OPAQUE.search(detail) and len(detail) <= 500
                and ((marked and _CONSTRAINT.search(detail)) or _EXPLICIT_CONSTRAINT.search(detail))):
            candidates[detail] = number
    if len(candidates) != 1:
        return None
    detail, line = next(iter(candidates.items()))
    if not ends_step([_clean(raw.lstrip("\ufeff")) for raw in log.splitlines()], line - 1):
        return None
    return TimedDiagnostic(failed["name"], index, line, detail)


def _failed_segments(lines: list[str]) -> Iterator[tuple[str, int, int]]:
    start = None
    for i, line in enumerate(lines):
        if step := _START.fullmatch(line):
            start = (step[1], i)
        elif start is not None and (_EXIT.fullmatch(line) or _FAILED.match(line)):
            yield start[0], start[1], i
            start = None


def link_failed_step(log: str) -> FailedStep | None:
    """Return one defensible chain; unresolved or competing failed steps abstain."""
    lines = [_clean(line.lstrip("\ufeff")) for line in log.splitlines()]
    steps = list(_failed_segments(lines))
    if len(steps) != 1:
        return None
    command, start, end = steps[0]
    preamble_end = next((i for i in range(start + 1, end) if lines[i] == "##[endgroup]"), None)
    if preamble_end is None:
        return None
    diagnostics: dict[str, int] = {}
    for i in range(preamble_end + 1, end):
        line = lines[i]
        # A runner prints the command in its group preamble. Only evaluate output.
        if line.startswith(("##[group]", "##[endgroup]", "[command]")):
            continue
        marked = _DIAGNOSTIC.fullmatch(line)
        if marked:
            detail = marked[1].strip()
        elif i == end - 1 and _REQUEST.match(line):
            detail = line
        else:
            continue
        if _CONSTRAINT.search(detail) and not _OPAQUE.search(detail):
            diagnostics[detail] = i
    if len(diagnostics) != 1:
        return None
    detail, at = next(iter(diagnostics.items()))
    if not ends_step(lines, at):
        return None
    return FailedStep(command, start + 1, detail, at + 1, end + 1)
