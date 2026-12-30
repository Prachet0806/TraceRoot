"""Deterministic failure observations from redacted CI job logs.

Each observation cites original, one-based log lines. A match describes what a
tool reported; it does not establish why the job failed. Unrecognized formats
produce no observations so the report can abstain.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any


PARSER_VERSION = "ci-log-3"
# Job conclusions that break a run and therefore need a log and an explanation.
FAILED_CONCLUSIONS = ("failure", "timed_out")
_GITHUB_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z ")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_PYTHON_EXCEPTION = re.compile(r"^([A-Z][A-Za-z0-9_.]*)(?::\s*(.*))?$")
_PYTEST_RESULT = re.compile(r"^(FAILED|ERROR)\s+(\S+)(?:\s+-\s+(.+))?$")
_UNITTEST_RESULT = re.compile(r"^(FAIL|ERROR):\s+(test\S+)(?:\s+\(([^)]+)\))?$")
_TSC_DIAGNOSTIC = re.compile(
    r"^(?P<path>\S+\.[cm]?[jt]sx?)(?:\((?P<line1>\d+),(?P<col1>\d+)\)|"
    r":(?P<line2>\d+):(?P<col2>\d+))\s*[:\-]\s*error\s+"
    r"(?P<code>TS\d{4,5}):\s*(?P<message>.+)$", re.IGNORECASE)
_TSC_BARE = re.compile(r"^error\s+(TS\d{4,5}):\s*(.+)$", re.IGNORECASE)
_ESLINT_FILE = re.compile(r"^(?:[A-Za-z]:[\\/]|[./~]|[A-Za-z_])[\w./\\~@-]*\.[cm]?[jt]sx?$")
_ESLINT_DIAGNOSTIC = re.compile(r"^\d+:\d+\s+error\s+(.+?)(?:\s{2,}(\S+))?$")
_PYTHON_LINT = re.compile(r"^(\S+\.py):\d+:\d+:\s+([A-Z]\d{3,4})\s+(.+)$")
_MYPY = re.compile(r"^(\S+\.py):\d+(?::\d+)?:\s+error:\s+(.+?)(?:\s+\[([\w-]+)\])?$")
_JS_TEST_FILE = re.compile(r"^(?:FAIL|FAIL\s+)(\S+\.(?:test|spec)\.[cm]?[jt]sx?)(?:\s+>\s+(.+))?$", re.IGNORECASE)
_JS_EXCEPTION = re.compile(r"^((?:Error|[A-Z][A-Za-z]*?(?:Error|Exception))):\s*(.+)$")
_NODE_FRAME = re.compile(r"^(?:at\s+|\[at\s+).*(?:\.[cm]?[jt]sx?:\d+|node:internal)")
_PIP_ERROR = re.compile(
    r"^ERROR:\s+((?:Could not find a version that satisfies the requirement|"
    r"No matching distribution found for|Failed building wheel for|"
    r"Could not build wheels for|Could not install packages due to an OSError|"
    r"ResolutionImpossible|Cannot install )\b.*)$")
_BUNDLER_ERROR = re.compile(
    r"^(?:Module not found:\s+(.+)|(?:\u2718\s+)?\[ERROR\]\s+(.+)|"
    r"(?:\[vite\]:\s*)?Rollup failed to resolve import\s+(.+)|"
    r"\[plugin:vite:import-analysis\]\s+Failed to resolve import\s+(.+))$", re.IGNORECASE)
_PYTHON_FILE = re.compile(r'^File "[^"\n]+\.py", line \d+(?:, in .+)?$')
_PYTEST_PROGRESS = re.compile(r"^(\S+\.py::\S+)\s+(FAILED|ERROR)(?:\s+\[\s*\d+%\])?$")
_PLAYWRIGHT_FAILURE = re.compile(
    r"^\d+\)\s+(?:\[[^\]]+\]\s+[›>]\s+)?"
    r"(\S+\.(?:test|spec)\.[cm]?[jt]sx?:\d+:\d+)\s+[›>]\s+(.+?)(?:\s+=+)?$")


def _clean(line: str) -> str:
    return _ANSI.sub("", _GITHUB_PREFIX.sub("", line)).strip()


def _observation(kind: str, error_class: str, message: str, start: int, end: int,
                 *, test_name: str = "") -> dict[str, Any]:
    message = message[:500]
    test_name = test_name[:500]
    material = "|".join((PARSER_VERSION, kind, error_class, test_name, message))
    result: dict[str, Any] = {"kind": kind, "error_class": error_class,
                              "message": message, "line_start": start, "line_end": end,
                              "fingerprint": hashlib.sha256(material.encode("utf-8")).hexdigest()}
    if test_name:
        result["test_name"] = test_name
    return result


def parse_observations(redacted_log: str) -> list[dict[str, Any]]:
    """Parse known failures from already-redacted text, preserving source lines."""
    lines = [_clean(line) for line in redacted_log.splitlines()]
    found: list[dict[str, Any]] = []
    traceback_start: int | None = None
    compile_start: int | None = None
    syntax_file: int | None = None
    eslint_file: tuple[int, str] | None = None
    build_until = 0
    for index, line in enumerate(lines, 1):
        if line.endswith("Traceback (most recent call last):"):
            traceback_start = index
            continue
        if line.startswith("*** Error compiling "):
            compile_start = index
            continue
        if traceback_start is not None and index - traceback_start <= 200:
            exception = _PYTHON_EXCEPTION.fullmatch(line)
            if exception and (exception.group(2) is not None or exception.group(1) in
                              {"SystemExit", "KeyboardInterrupt"}):
                found.append(_observation("PYTHON_TRACEBACK", exception.group(1),
                                          exception.group(2) or exception.group(1),
                                          traceback_start, index))
                traceback_start = None
                continue
        if _PYTHON_FILE.fullmatch(line):
            syntax_file = index
            continue
        if syntax_file is not None and index - syntax_file <= 5:
            syntax = re.match(r"^(SyntaxError|IndentationError|TabError):\s*(.+)$", line)
            if syntax and traceback_start is None and compile_start is None:
                found.append(_observation("PYTHON_SYNTAX_ERROR", syntax.group(1),
                                          syntax.group(2), syntax_file, index))
                syntax_file = None
                continue
        if compile_start is not None and index - compile_start <= 8:
            syntax = re.match(r"^(?:SyntaxError|IndentationError|TabError):\s*(.+)$", line)
            if syntax:
                found.append(_observation("PYTHON_COMPILE_ERROR", line.split(":", 1)[0],
                                          syntax.group(1), compile_start, index))
                compile_start = None
                continue

        pytest = _PYTEST_RESULT.match(line)
        if pytest and ("::" in pytest.group(2) or pytest.group(2).endswith(".py")):
            found.append(_observation("PYTEST_FAILURE" if pytest.group(1) == "FAILED" else "PYTEST_ERROR",
                                      "PYTEST_FAILURE" if pytest.group(1) == "FAILED" else "PYTEST_ERROR",
                                      pytest.group(3) or "test failed", index, index,
                                      test_name=pytest.group(2)))
            continue
        collection = re.match(r"^ERROR collecting (\S+\.py)(?:\s+.*)?$", line)
        if collection:
            found.append(_observation("PYTEST_COLLECTION_ERROR", "PYTEST_COLLECTION_ERROR",
                                      "pytest collection failed", index, index,
                                      test_name=collection.group(1)))
            continue
        progress = _PYTEST_PROGRESS.match(line)
        if progress:
            found.append(_observation("PYTEST_FAILURE" if progress.group(2) == "FAILED" else "PYTEST_ERROR",
                                      "PYTEST_FAILURE" if progress.group(2) == "FAILED" else "PYTEST_ERROR",
                                      "pytest reported " + progress.group(2), index, index,
                                      test_name=progress.group(1)))
            continue
        unittest = _UNITTEST_RESULT.match(line)
        if unittest:
            test_name = unittest.group(2) + (f" ({unittest.group(3)})" if unittest.group(3) else "")
            found.append(_observation("UNITTEST_FAILURE" if unittest.group(1) == "FAIL" else "UNITTEST_ERROR",
                                      "UNITTEST_FAILURE" if unittest.group(1) == "FAIL" else "UNITTEST_ERROR",
                                      f"unittest reported {unittest.group(1)}", index, index,
                                      test_name=test_name))
            continue
        pip = _PIP_ERROR.match(line)
        if pip:
            found.append(_observation("PIP_INSTALL_ERROR", "PIP_INSTALL_ERROR",
                                      pip.group(1), index, index))
            continue
        lint = _PYTHON_LINT.match(line)
        if lint:
            found.append(_observation("PYTHON_LINT_ERROR", lint.group(2), line, index, index))
            continue
        mypy = _MYPY.match(line)
        if mypy:
            found.append(_observation("PYTHON_TYPE_ERROR", mypy.group(3) or "MYPY_ERROR",
                                      line, index, index))
            continue

        npm = re.match(r"^npm (?:error|ERR!) code (E[A-Z0-9_]+)$", line)
        if npm:
            detail = next(((offset, candidate) for offset, candidate in
                           enumerate(lines[index:index + 3], 1)
                           if re.match(r"^npm (?:error|ERR!) (?!code\b|$).+", candidate)), None)
            found.append(_observation("NPM_INSTALL_ERROR", npm.group(1),
                                      detail[1] if detail else line, index,
                                      index + detail[0] if detail else index))
            continue
        npm_script = re.match(r'^npm (?:error|ERR!) Missing script:\s+(.+)$', line)
        if npm_script:
            found.append(_observation("NPM_SCRIPT_ERROR", "NPM_SCRIPT_ERROR",
                                      npm_script.group(1), index, index))
            continue
        tsc = _TSC_DIAGNOSTIC.match(line)
        if tsc:
            found.append(_observation("TYPESCRIPT_DIAGNOSTIC", tsc.group("code").upper(),
                                      line, index, index))
            continue
        bare = _TSC_BARE.match(line)
        if bare:
            found.append(_observation("TYPESCRIPT_DIAGNOSTIC", bare.group(1).upper(),
                                      line, index, index))
            continue
        if _ESLINT_FILE.fullmatch(line):
            eslint_file = (index, line)
            continue
        lint_result = _ESLINT_DIAGNOSTIC.match(line)
        if lint_result and eslint_file is not None and index - eslint_file[0] <= 30:
            found.append(_observation("ESLINT_DIAGNOSTIC", lint_result.group(2) or "ESLINT_ERROR",
                                      f"{eslint_file[1]}:{line}", eslint_file[0], index))
            continue
        if line.startswith("Error: Failed to load parser ") and "eslint" in line.lower():
            found.append(_observation("ESLINT_PARSER_ERROR", "ESLINT_PARSER_ERROR",
                                      line[7:], index, index))
            continue
        playwright = _PLAYWRIGHT_FAILURE.match(line)
        if playwright:
            found.append(_observation("JS_TEST_FAILURE", "PLAYWRIGHT_FAILURE",
                                      playwright.group(2), index, index,
                                      test_name=playwright.group(1)))
            continue
        js_test = _JS_TEST_FILE.match(line)
        if js_test:
            found.append(_observation("JS_TEST_FAILURE", "JS_TEST_FAILURE",
                                      line, index, index,
                                      test_name=js_test.group(1) +
                                      (f" > {js_test.group(2)}" if js_test.group(2) else "")))
            continue
        if re.match(r"^Error: (?:Turbopack|Webpack) build failed\b", line):
            build_until = index + 12
            continue
        if index <= build_until and line.startswith("Error: ") and not line.startswith("Error: Error evaluating "):
            found.append(_observation("JS_BUILD_ERROR", "JS_BUILD_ERROR",
                                      line[7:], index, index))
            build_until = 0
            continue
        next_type = re.match(r"^Type error:\s+(.+)$", line)
        if next_type:
            found.append(_observation("TYPESCRIPT_BUILD_ERROR", "TYPESCRIPT_BUILD_ERROR",
                                      next_type.group(1), index, index))
            continue
        bundler = _BUNDLER_ERROR.match(line)
        if bundler:
            found.append(_observation("JS_BUNDLER_ERROR", "JS_BUNDLER_ERROR",
                                      line, index, index))
            continue
        node = _JS_EXCEPTION.match(line)
        if node and any(_NODE_FRAME.match(next_line) for next_line in lines[index:index + 4]):
            frame_offset = next(offset for offset, next_line in
                                enumerate(lines[index:index + 4], 1)
                                if _NODE_FRAME.match(next_line))
            found.append(_observation("NODE_EXCEPTION", node.group(1),
                                      node.group(2), index, index + frame_offset))
    return found
