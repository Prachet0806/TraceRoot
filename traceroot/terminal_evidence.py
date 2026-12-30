"""Evidence patterns that tie structured tool output to a failed check."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class Mechanism:
    rule: str
    text: str
    spans: tuple[tuple[int, int], ...]


NONZERO_EXIT = re.compile(r"##\[error\]Process completed with exit code [1-9]\d*\.")
_STEP = "##[group]Run "
_PYTEST_SETUP = re.compile(r"_+\s+ERROR at setup of\s+([\w.]+)(?:\[.+\])?\s+_+")
_PYTEST_SUMMARY = re.compile(r"ERROR ([^\s]+\.py::\S+)\s+-\s+([\w.]+): (.{1,240})")
_PYTEST_EXCEPTION = re.compile(r"E\s+([\w.]+): (.{1,240})")
_SHOWN_VALUE = re.compile(r"(\w+)\s*=\s*(\[\]|\{\}|None|''|\"\")")
_TYPE_DIAGNOSTIC = re.compile(r"(\S{1,240}\.py:\d+(?::\d+)?): error:\s+(.{1,500})")
_DEPENDABOT_END = "##[error]Dependabot encountered an error performing the update"
_DEPENDABOT_FIELD = re.compile(r'\|\s*\|\s*"(dependency-name|latest-resolvable-version|lowest-non-vulnerable-version)":\s*"([^"]{1,100})".*')
_AUDIT_LEVEL = re.compile(r"npm audit --audit-level(?:=|\s+)(low|moderate|high|critical)(?:\s.*)?")
_AUDIT_SUMMARY = re.compile(r"\d+ vulnerabilit(?:y|ies) \(([^)]+)\)")
_SEVERITIES = ("low", "moderate", "high", "critical")
_RUFF_RUN = re.compile(r"ruff format\b.*(?:--check|--diff)(?:\s|$).*")
_RUFF_SUMMARY = re.compile(r"(\d+) files? would be reformatted(?:, .+)?")
_WHEEL_ERROR = re.compile(r"ERROR: Failed building wheel for ([\w.-]+)")
_MISSING_HEADER = re.compile(
    r"""(?:fatal error(?: [A-Z]\d+)?:\s*)?(?:Cannot open include file:\s*)?['"]?"""
    r"""([\w./\\+-]+\.h)['"]?: No such file or directory""", re.IGNORECASE)
_COMPILE_TERMINAL = re.compile(r".*\bexit [1-9]\d*\b.*(?:pip install|build wheel).*", re.IGNORECASE)


def _span(start: int, end: int | None = None) -> tuple[int, int]:
    return start + 1, (end if end is not None else start) + 1


def _find_setup_error(lines: list[str], start: int, end: int) -> Mechanism | None:
    summaries = [(i, m) for i in range(start, end)
                 if (m := _PYTEST_SUMMARY.fullmatch(lines[i]))]
    if len(summaries) != 1:
        return None
    outcome, summary = summaries[0]
    headings = [(i, m) for i in range(start, outcome)
                if (m := _PYTEST_SETUP.fullmatch(lines[i]))]
    if len(headings) != 1:
        return None
    heading, test = headings[0]
    node = summary[1].split("::")[1:]
    if ".".join(node).split("[", 1)[0] != test[1]:
        return None
    exceptions = [i for i in range(heading + 1, outcome)
                  if (m := _PYTEST_EXCEPTION.fullmatch(lines[i])) and m.groups() == (summary[2], summary[3])]
    if len(exceptions) != 1:
        return None
    exception = exceptions[0]
    evidence = max(heading + 1, exception - 18)
    values = [(i, m) for i in range(evidence, exception)
              if (m := _SHOWN_VALUE.fullmatch(lines[i])) and re.search(rf"\b{re.escape(m[1])}\b", summary[3])]
    detail = f" The traceback shows {values[0][1][0]}." if len(values) == 1 else ""
    return Mechanism("pytest-setup-exception",
                     f"Pytest failed while setting up {test[1]}: {summary[2]}: {summary[3]}.{detail}",
                     (_span(heading), _span(evidence, exception), _span(outcome, end)))


def _dependabot(lines: list[str], end: int) -> Mechanism | None:
    start = max(0, end - 2000)  # the table lists every conflicting package
    codes = [i for i in range(start, end) if "security_update_not_possible" in lines[i]]
    if len(codes) != 1:
        return None
    fields = [(i, m) for i in range(codes[0] + 1, end)
              if (m := _DEPENDABOT_FIELD.fullmatch(lines[i]))]
    data = {m[1]: m[2] for _, m in fields}
    if len(fields) != 3 or len(data) != 3:
        return None
    return Mechanism("dependabot-unresolvable-fix",
                     f"Dependabot could not resolve a patched version of {data['dependency-name']}. "
                     f"The latest resolvable version was {data['latest-resolvable-version']}, and "
                     f"the first non-vulnerable version reported was {data['lowest-non-vulnerable-version']}.",
                     (_span(codes[0], fields[-1][0]), _span(end)))


def _audit(lines: list[str], start: int, end: int) -> Mechanism | None:
    level = _AUDIT_LEVEL.fullmatch(lines[start].removeprefix(_STEP))
    reports = [(i, m) for i in range(max(start + 1, end - 60), end)
               if (m := _AUDIT_SUMMARY.fullmatch(lines[i]))]
    if not level or len(reports) != 1:
        return None
    at, summary = reports[0]
    counts = {name: int(n) for n, name in re.findall(r"(\d{1,8}) (low|moderate|high|critical)", summary[1])}
    qualifying = sum(counts.get(name, 0) for name in _SEVERITIES[_SEVERITIES.index(level[1]):])
    if not qualifying:
        return None
    return Mechanism("npm-audit-threshold",
                     f"npm audit exited nonzero with {qualifying} reported finding(s) at or above "
                     f"the {level[1]} severity threshold.",
                     (_span(start), _span(at), _span(end)))


def _format(lines: list[str], start: int, end: int) -> Mechanism | None:
    if not _RUFF_RUN.fullmatch(lines[start].removeprefix(_STEP)):
        return None
    records = [(i, m) for i in range(start + 1, end)
               if (m := _RUFF_SUMMARY.fullmatch(lines[i])) and int(m[1]) > 0]
    if len(records) != 1:
        return None
    at, summary = records[0]
    file_spans = [(i, line[4:]) for i, line in enumerate(lines[at + 1:end], at + 1)
                  if line.startswith("--- ") and 4 < len(line) <= 244]
    affected = f"{summary[1]} file(s)"
    cite = (_span(start), _span(at), _span(end))
    if summary[1] == "1" and len(file_spans) == 1:
        offset, affected = file_spans[0]
        cite = (_span(start), _span(at, offset), _span(end))
    return Mechanism("ruff-format-check",
                     f"Ruff's format check exited nonzero because it would reformat {affected}.", cite)


def _mypy_hook(lines: list[str], start: int, end: int) -> Mechanism | None:
    hooks = [i for i in range(max(start, end - 80), end - 1)
             if lines[i] == "- hook id: mypy" and re.fullmatch(r"- exit code: [1-9]\d*", lines[i + 1])]
    if len(hooks) != 1:
        return None
    first = hooks[0]
    stop = next((i for i in range(first + 2, end)
                 if lines[i].startswith(("Found ", "- hook id:"))), end)
    diagnostics = [(i, m) for i in range(first + 2, stop)
                   if (m := _TYPE_DIAGNOSTIC.fullmatch(lines[i]))]
    if len(diagnostics) != 1 or stop == end or not lines[stop].startswith("Found 1 error in 1 file "):
        return None
    at, diagnostic = diagnostics[0]
    return Mechanism("mypy-hook-type-error",
                     f"The mypy hook rejected {diagnostic[1]}: {diagnostic[2]}.",
                     (_span(first, first + 1), _span(at, stop), _span(end)))


def _native_wheel(lines: list[str], start: int, end: int) -> Mechanism | None:
    failures = [(i, m) for i in range(start, end) if (m := _WHEEL_ERROR.fullmatch(lines[i]))]
    if len(failures) != 1:
        return None
    at, failed = failures[0]
    headers = [(i, m) for i in range(max(start, at - 90), at)
               if (m := _MISSING_HEADER.search(lines[i]))]
    terminal = next((i for i in range(at + 1, end) if _COMPILE_TERMINAL.fullmatch(lines[i])), None)
    if not headers or terminal is None:
        return None
    names = ", ".join(sorted({m[1] for _, m in headers}))
    if len(names) > 250:
        return None
    return Mechanism("native-wheel-missing-header",
                     f"The {failed[1]} wheel build failed because the compiler could not find "
                     f"the required header(s) {names}.",
                     (*(_span(i) for i, _ in headers), _span(at), _span(terminal, end)))


def find_terminal_mechanisms(lines: list[str]) -> Iterator[Mechanism]:
    start = 0
    for end, line in enumerate(lines):
        if line.startswith(_STEP):
            start = end
        if line == _DEPENDABOT_END:
            if found := _dependabot(lines, end):
                yield found
        if not NONZERO_EXIT.fullmatch(line):
            continue
        bounded = max(start, end - 500)
        for rule in (_find_setup_error, _audit, _format, _mypy_hook, _native_wheel):
            if found := rule(lines, bounded, end):
                yield found
        start = end + 1
