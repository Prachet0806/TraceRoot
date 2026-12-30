"""Independent step attribution and evidence-backed, tool-neutral explanations."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .step_evidence import (
    _CONSTRAINT, _DIAGNOSTIC, _EXIT, _EXPLICIT_CONSTRAINT, _FAILED, _OPAQUE,
    _TIMESTAMP, _time,
)
from .log_parser import _clean
from .tool_errors import ends_step

VERSION = "step-evidence-4"
MODES = frozenset({"attribution", "explanation"})
_START_ACTION = re.compile(r"##\[start-action display=([^;\]]{1,240});id=([^;\]]{1,240})(?:;[^\]]*)?\]")
_END_ACTION = re.compile(r"##\[end-action id=([^;\]]{1,240});([^\]]+)\]")
_FAILURE = re.compile(r"(?:^|;)(?:conclusion|outcome)=failure(?:;|$)")
_NONFAILURE = re.compile(r"(?:^|;)(?:conclusion|outcome)=(?!failure(?:;|$))[^;]+")
_EXPECTED = re.compile(r"(?:[E>]\s+)?expected:\s*(.{1,180})", re.I)
_OBSERVED = re.compile(r"(?:[E>]\s+)?(?:actual|observed|obtained|received):\s*(.{1,180})", re.I)
_MISMATCH = re.compile(r"(?:E\s+)?(?:assertion|comparison|validation|check)\s+failed\b", re.I)
_POSITIONED = re.compile(r"\S{1,240}:\d+(?::\d+)?:\s+(?:fatal )?error:\s*(.{1,360})", re.I)
_INCOMPATIBLE = re.compile(r"\b(?:has no attribute|has no member|cannot write|differs from|"
                           r"cannot (?:read|open|find) [\w/.-]+|"
                           r"does not match|must (?:not |end|start)|"
                           r"(?:exceeds|below) the (?:allowed|required|maximum|minimum))\b", re.I)


@dataclass(frozen=True)
class StepOutput:
    name: str
    metadata_line: int
    lines: tuple[tuple[int, str], ...]
    anchors: tuple[int, ...]


@dataclass(frozen=True)
class Explanation:
    observed: str
    lines: tuple[int, ...]
    expected: str | None = None


def _name(value: str) -> str:
    return " ".join(value.casefold().removeprefix("run ").split())


def _ordered_action(records: list[tuple[int, str, str]], step: dict,
                    known_names: set[str]) -> tuple[int, int] | None:
    """Require a unique named action, matching terminal ID and metadata time buckets."""
    name = _name(step["name"])
    starts = [(line, stamp, m[2]) for line, stamp, text in records
              if (m := _START_ACTION.fullmatch(text)) and _name(m[1]) == name]
    if len(starts) != 1:
        return None
    start, stamp, action_id = starts[0]
    ends = [(line, at, m[2]) for line, at, text in records
            if (m := _END_ACTION.fullmatch(text)) and m[1] == action_id]
    if len(ends) != 1:
        return None
    end, terminal, result = ends[0]
    opened, closed = _time(stamp), _time(terminal)
    first, last = _time(step.get("started_at")), _time(step.get("completed_at"))
    if (not first or not last or not opened or not closed or not start < end or not _FAILURE.search(result)
            or not first[0] <= opened[0] < first[0] + first[1]
            or not last[0] <= closed[0] < last[0] + last[1]
            or closed[0] < opened[0] or _NONFAILURE.search(result)):
        return None
    # Ignore nested implementation actions, but reject another identifiable top-level step.
    if any(start < line < end and (m := _START_ACTION.fullmatch(text))
           and _name(m[1]) in known_names for line, _, text in records):
        return None
    return start, end


def attribute_failed_step(log: str, steps: list[dict]) -> StepOutput | None:
    failed = [(i, step) for i, step in enumerate(steps, 1) if step["conclusion"] == "failure"]
    if len(failed) != 1 or any(s["conclusion"] not in {"success", "failure", "skipped", "neutral"}
                                for s in steps):
        return None
    index, step = failed[0]
    names = [_name(s["name"]) for s in steps]
    records, output = [], []
    preamble = False
    for number, raw in enumerate(log.splitlines(), 1):
        stamp = _TIMESTAMP.fullmatch(raw.lstrip("\ufeff"))
        if not stamp:
            continue
        payload = stamp[2]
        line = _clean(payload)
        records.append((number, stamp[1], line))
        if line.startswith("##[group]Run "):
            preamble = True
        elif line == "##[endgroup]":
            preamble = False
        if not preamble and not line.startswith(("##[", "[command]")) and not payload.startswith("\x1b[36;1m"):
            output.append((number, stamp[1], line))
        elif not preamble and _DIAGNOSTIC.fullmatch(line) and not _EXIT.fullmatch(line):
            output.append((number, stamp[1], line))

    ordered = None
    if names.count(_name(step["name"])) == 1:
        try:
            ordered = _ordered_action(records, step, set(names))
        except OverflowError:
            return None
    if ordered:
        start, end = ordered
        bounds = {line: _time(stamp)[0] for line, stamp, _ in records if line in ordered}
        bounded = tuple((line, text) for line, stamp, text in output
                        if start < line < end and text and (moment := _time(stamp))
                        and bounds[start] <= moment[0] <= bounds[end])
        return StepOutput(step["name"], index, bounded, ordered)

    intervals = {}
    for i, value in enumerate(steps, 1):
        first, last = _time(value.get("started_at")), _time(value.get("completed_at"))
        if not first or not last:
            if value["conclusion"] == "skipped" and not first and not last:
                continue
            return None
        if last[0] < first[0]:
            return None
        try:
            intervals[i] = (first[0], first[0] + first[1], last[0], last[0] + last[1])
        except OverflowError:
            return None
    _, start, end, _ = intervals[index]
    other = [(limits[0], limits[3]) for i, limits in intervals.items() if i != index]
    bounded = []
    for number, stamp, line in output:
        moment = _time(stamp)
        if moment and line and start <= moment[0] < end and not any(
                earlier <= moment[0] < later for earlier, later in other):
            bounded.append((number, line))
    return StepOutput(step["name"], index, tuple(bounded), ())


def explain_step(step: StepOutput, *, structured: bool) -> Explanation | None:
    candidates: dict[tuple[str, str | None], Explanation] = {}
    values: list[tuple[int, str, bool]] = []
    mismatch_lines = []
    for line, text in step.lines:
        marked = _DIAGNOSTIC.fullmatch(text)
        detail = marked[1].strip() if marked else text
        if marked and _OPAQUE.search(detail) and not _FAILED.match(text):
            return None
        if _OPAQUE.search(detail) or len(detail) > 500:
            continue
        positional = _POSITIONED.fullmatch(text) if structured else None
        if ((marked and _CONSTRAINT.search(detail)) or _EXPLICIT_CONSTRAINT.search(detail)
                or (structured and ((positional and _INCOMPATIBLE.search(positional[1]))
                                    or (marked and _INCOMPATIBLE.search(detail))))):
            candidates[(detail, None)] = Explanation(detail, (line,))
        if structured:
            if _MISMATCH.match(detail):
                mismatch_lines.append(line)
            if expected := _EXPECTED.fullmatch(detail):
                values.append((line, expected[1].strip(), True))
            elif actual := _OBSERVED.fullmatch(detail):
                values.append((line, actual[1].strip(), False))
    if values:
        if len(values) != 2:
            return None
        left, right = values
        if right[0] - left[0] > 5 or left[2] == right[2] or left[1] == right[1]:
            return None
        context = [line for line in mismatch_lines if 0 < left[0] - line <= 4]
        if len(context) != 1:
            return None
        observed, expected = (right, left) if left[2] else (left, right)
        candidates[(observed[1], expected[1])] = Explanation(
            observed[1], (context[0], left[0], right[0]), expected[1])
    if len(candidates) != 1:
        return None
    found = next(iter(candidates.values()))
    last = max(found.lines)
    # A message the step carried on after is not shown to be why it stopped.
    return found if ends_step([text for line, text in step.lines if line >= last], 0) else None
