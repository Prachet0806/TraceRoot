"""General rules: a tool's own error, its own failure count, then the failed step's exit.

A tool can fail without failing the step (``mypy || true``). So nothing but known wrapper
output may sit between the cited error and the exit, and steps that tolerate failures abstain.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from .log_parser import _ESLINT_DIAGNOSTIC, _MYPY, _PYTEST_RESULT, _TSC_DIAGNOSTIC, _clean
from .terminal_evidence import Mechanism

MAX_CAUSES = 3
_STEP = "##[group]Run "
_END = re.compile(
    r"##\[error\](?:Process completed with exit code [1-9]\d*\.?|"
    r"(?:Final attempt failed\. )?Child_process exited with error code [1-9]\d*|"
    r"The process '[^']+' failed with exit code [1-9]\d*|Unhandled error: .+)")
_TOLERATED = re.compile(r"\|\||\bset \+e\b|--exit-zero\b")
_WRAPPER = re.compile(
    r"|npm (?:ERR!|error)\b.*|(?:\[?\s*ELIFECYCLE\]?|error Command failed|info Visit)\b.*|"
    r".+: exit [1-9]\d* \(.+|.+: FAIL code [1-9]\d* .*|evaluation failed.*|\.pkg: _exit.*|nox > .*|"
    r"make(?:\[\d+\])?: .*(?:Error [1-9]\d*|Leaving directory.*)|error: script .* exited with code \d+|"
    r"(?:at |❯|⎯|\^).*|Serialized Error:.*|Node\.js v.*|##\[endgroup\]|"
    r"##\[error\].*\b(?:exit status|exit code|exited with).*|(?:help|hint): .*|error: Command \[.*|"
    r"(?:Time|Snapshots|Tests|Test Suites|Test Files|Start at|Duration)\b:?\s.*|Ran all test suites.*|"
    r"-{10,}|Your code has been rated at .*|Tasks:\s+\d+ successful, \d+ total|Cached:\s+\d+ cached, \d+ total|"
    r"Failed:\s+\S+#\S+|ERROR\s+run failed: .*|(?:##\[error\]|\S+:\s+ERROR\s+)command .* exited \(\d+\)|"
    r"Finished in .*|\[\*\] \d+ fixable.*|No fixes available.*|\d+ errors? and \d+ warnings? potentially fixable.*")
# These name a failed child process, not the reason it failed.
_OPAQUE = re.compile(r"CalledProcessError|TimeoutExpired|SystemExit|ExecaError|Command failed|"
                     r"\bexit(?:ed)? (?:with|code|status)\b|non-zero exit", re.I)

_PYRIGHT = re.compile(r"\S+\.pyi?:\d+:\d+ - error: .+")
_RUFF = re.compile(r"\S+\.pyi?:\d+:\d+: [A-Z]+\d+ .+")
_ANNOTATED_ERROR = re.compile(r"##\[error\](\S+\.\w+:\d+:\d+: (?![A-Z]\d{4}:)[\w-]+: .+)")
_ANNOTATED_LINT = re.compile(r"##\[(?:warning|error)\](\S+\.\w+:\d+:\d+: .+)")
_PYLINT = re.compile(r"(?:##\[(?:warning|error)\])?\S+\.pyi?:\d+:\d+: [CRWEF]\d{4}: .+")
_ZIZMOR = re.compile(r"##\[(?:warning|error)\]\S+\.ya?ml:\d+: .+")
_NO_SUMMARY = re.compile(r"(?!)")
# These tools print no error count, so the output must also show that the tool ran.
_RAN = {"pylint": re.compile(r"\*{5,} Module .+"), "zizmor": re.compile(r"INFO zizmor: .+")}
# (tool, error line, summary with the error count, summary required)
_CHECKERS = (
    ("mypy", _MYPY, re.compile(r"Found (\d+) errors? in \d+ files?\b.*"), True),
    ("Pyright", _PYRIGHT, re.compile(r"(\d+) errors?, \d+ warnings?, \d+ informations?.*"), True),
    ("TypeScript", _TSC_DIAGNOSTIC, re.compile(r"Found (\d+) errors?\b.*"), False),
    ("ESLint", _ESLINT_DIAGNOSTIC, re.compile(r"✖ \d+ problems? \((\d+) errors?, .*"), True),
    ("Ruff", _RUFF, re.compile(r"Found (\d+) errors?\."), True),
    ("oxlint", _ANNOTATED_LINT, re.compile(r"Found (\d+) warnings? and 0 errors\."), True),
    ("pylint", _PYLINT, _NO_SUMMARY, False),
    ("zizmor", _ZIZMOR, _NO_SUMMARY, False),
    ("The code check", _ANNOTATED_ERROR, re.compile(r"Found (\d+) errors?\."), False),
)
_HOOK = re.compile(r"(.+?)\.{3,}(?:\(.*\))?(Passed|Failed|Skipped)")
_PYTEST_TOTAL = re.compile(r"=+ (.*\b\d+ (?:failed|errors?)\b.*) in [\d.]+s.*")
_PYTEST_ROW = re.compile(r"(FAILED|ERROR)\s+([^\s\[]+(?:\[.*?\])?)(?:\s+-\s+(.+))?")  # test ids may hold spaces
_PYTEST_E = re.compile(r"E\s+([\w.]+(?:: .+)?|assert .+)")
_EXCEPTION = re.compile(r"(?:Uncaught )?((?:[\w.]+\.)?[A-Z]\w*(?:Error|Exception)|Error)(?: \[\w+\])?: (.+)")
_TESTS_FAILED = re.compile(r"Tests:?\s+(\d+) failed\b.*")
_SNAPSHOTS = re.compile(r"(?:[›>] )?(\d+) snapshots? failed from \d+ test suites?\..*")
_FATAL = re.compile(r"(?:##\[error\])?fatal: (.+)")
_TRANSFER = re.compile(r"##\[error\](.*\b(?:download|install|fetch|upload)\w*\b.*\bfailed\b.*)", re.I)
_HTTP = re.compile(r"\bHTTP (?:error )?([45]\d\d)\b", re.I)
_NETWORK = re.compile(
    r"\bi/o timeout\b|\bconnection (?:reset by peer|timed out)\b|TLS handshake timeout|Could not resolve host|"
    r"Temporary failure in name resolution|\b(?:ETIMEDOUT|ECONNRESET|EAI_AGAIN)\b|\bread timed out\b", re.I)
_LOCAL = re.compile(r"\blocalhost\b|\b127\.0\.0\.1\b|\[::1\]")
_COVERAGE = re.compile(
    r"Coverage failure: total of [\d.]+ is less than fail-under=[\d.]+|"
    r"(?:FAIL |ERROR: )?Required test coverage of [\d.]+% not reached\. Total coverage: [\d.]+%|"
    r"ERROR: Coverage for \w+ \([\d.]+%\) does not meet .*threshold \([\d.]+%\)|"
    r'(?:Jest: )?"[^"]+" coverage threshold for \w+ \([\d.]+%\) not met: [\d.]+%')
_PYTEST_DONE = re.compile(r"=+ .*\b\d+ passed\b.* in [\d.]+s.*")
_NX_FAILED = re.compile(r"##\[group\]❌ > nx run (\S+)")
# Such messages report another job's failure, or advice that is not why the step failed.
_NOT_A_REASON = re.compile(r"\b(?:jobs?|steps?|workflows?|deprecat\w*)\b", re.I)
_SPHINX = re.compile(r"build finished with problems, (\d+) warnings? \(with warnings treated as errors\)\.")
_MISSING_FILE = re.compile(r".*\bfatal error: (\S+): No such file or directory")
_BUILD_FAILED = re.compile(r"(?:error|ERROR): Failed (?:to build|building wheel for) `?([\w.-]+).*")

Output = list[tuple[int, str]]            # (zero-based log line, cleaned text)
Finding = tuple[str, str, int, int, int]  # rule, text, first cited line, last cited line, last tool line


def ends_step(lines: list[str], at: int) -> bool:
    """Whether the step stopped soon after line ``at``, rather than carrying on past that message.

    shortcut: allows 5 unrecognized lines, tighten to 0 once these older rules parse tool output.
    """
    unexplained = 0
    for line in lines[at + 1:]:
        if _END.fullmatch(line) or line.startswith((_STEP, "Post job cleanup.")):
            break
        unexplained += not _WRAPPER.fullmatch(line)
    return unexplained <= 5


def _short(text: str, limit: int = 300) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _checker(out: Output) -> Iterator[Finding]:
    for tool, error, summary, required in _CHECKERS:
        errors = [(i, line) for i, line in out if error.match(line)]
        if not errors or (tool in _RAN and not any(_RAN[tool].fullmatch(line) for _, line in out)):
            continue
        totals = [(i, int(m[1])) for i, line in out if i > errors[-1][0] and (m := summary.fullmatch(line))]
        if required and (len(totals) != 1 or len(errors) > totals[0][1]):
            continue
        first, detail = errors[0]
        if tool == "mypy" and not detail.endswith("]"):  # pretty output wraps the message
            following = next((line for i, line in out if i == first + 1), "")
            if re.search(r"\[[\w-]+\]$", following):
                detail += " " + following
        if tool in ("oxlint", "pylint", "zizmor", "The code check"):
            detail = re.sub(r"^##\[\w+\]", "", detail)
        count, last = (totals[0][1], totals[0][0]) if totals else (len(errors), errors[-1][0])
        noun = {"oxlint": "warning", "pylint": "message", "zizmor": "finding"}.get(tool, "error")
        lead = f"reported {count} {noun}s, starting with" if count > 1 else f"reported one {noun}:"
        yield "checker-reported-errors", f"{tool} {lead} {_short(detail)}", first, last, last


def _hook(out: Output) -> Iterator[Finding]:
    states = [(at, m) for at, (_, line) in enumerate(out) if (m := _HOOK.fullmatch(line))]
    failed = [n for n, (_, m) in enumerate(states) if m[2] == "Failed"]
    if len(failed) != 1:
        return
    at, hook = states[failed[0]]
    stop = states[failed[0] + 1][0] if failed[0] + 1 < len(states) else len(out)
    section = out[at:stop]
    end = out[-1][0]
    changed = next((i for i, line in section[:6] if line == "- files were modified by this hook"), None)
    if changed is not None:
        files = [m[1] for _, line in out[at:] if (m := re.fullmatch(r"diff --git a/(\S+) b/\S+", line))]
        detail = ": " + ", ".join(files[:5]) + (" and others" if len(files) > 5 else "") if files else ""
        yield ("hook-modified-files", f"The pre-commit hook {hook[1]} failed because it changed files{detail}.",
               section[0][0], changed, end)
        return
    checked = list(_checker(section))
    for rule, text, _, last, _ in checked:
        yield rule, f"The pre-commit hook {hook[1]} failed. {text}", section[0][0], last, end
    code = next((n for n, (_, line) in enumerate(section[:6]) if re.fullmatch(r"- exit code: [1-9]\d*", line)), None)
    if checked or code is None:
        return
    first = next(((i, line) for i, line in section[code + 1:] if line and not line.startswith("- ")), None)
    if first and not re.search(r"warn|install|download|Traceback|^##\[", first[1], re.I) and not _OPAQUE.search(first[1]):
        yield ("hook-reported-errors", f"The pre-commit hook {hook[1]} failed. Its output starts with: "
               f"{_short(first[1])}", section[0][0], first[0], end)


def _describe(failures: dict[str, str], count: int) -> str | None:
    """Name every distinct error once; too many different errors have no short explanation."""
    causes: dict[str, str] = {}
    for test, message in failures.items():
        causes.setdefault(message, test)
    if not 1 <= len(causes) <= MAX_CAUSES or any(_OPAQUE.search(message) for message in causes):
        return None
    lead = f"{count} tests failed" if count > 1 else "One test failed"
    return f"{lead}. " + "; ".join(f"{_short(test, 160)}: {_short(message)}" for message, test in causes.items())


def _pytest(out: Output) -> Iterator[Finding]:
    details = [(i, m[1]) for i, line in out if (m := _PYTEST_E.fullmatch(line))]
    conftest = next((i for i, line in out if line.startswith("ImportError while loading conftest")), None)
    if conftest is not None and details and _EXCEPTION.fullmatch(details[-1][1]):
        at, message = details[-1]
        yield ("test-runner-reported-error", f"pytest could not load its conftest file: {_short(message)}",
               conftest, at, at)
        return
    totals = [(i, m[1]) for i, line in out if (m := _PYTEST_TOTAL.fullmatch(line))]
    start = next((i for i, line in out if "short test summary info" in line), None)
    if len(totals) != 1 or start is None:
        return
    end, total = totals[0]
    rows = [(i, m[2], m[3] or "") for i, line in out if start < i < end and (m := _PYTEST_ROW.fullmatch(line))]
    count = sum(int(n) for n in re.findall(r"(\d+) (?:failed|errors?)\b", total))
    if not rows or len(rows) != count:
        return
    failures = {}
    for _, test, message in rows:
        if not message or message.endswith("..."):
            matching = [text for _, text in details if text.startswith(message.removesuffix("..."))]
            # In a chain of exceptions, the last one is what failed the test.
            full = set(matching[-1:] if len(rows) == 1 else matching)
            if len(full) != 1:
                return
            message = full.pop()
        if not (_EXCEPTION.fullmatch(message) or message.startswith(("assert ", "Failed: "))):
            return
        failures[test] = message
    if text := _describe(failures, count):
        yield "test-runner-reported-error", text, rows[0][0], end, end


def _javascript(out: Output) -> Iterator[Finding]:
    totals = [(i, int(m[1])) for i, line in out if (m := _TESTS_FAILED.fullmatch(line))]
    if len(totals) != 1:
        return
    end, count = totals[0]
    snapshots = [(i, line, int(m[1])) for i, line in out if (m := _SNAPSHOTS.fullmatch(line))]
    if len(snapshots) == 1 and snapshots[0][2] == count:
        at, line, _ = snapshots[0]
        suites = re.search(r"from (\d+)", line)[1]
        yield ("test-runner-reported-error", f"{count} test snapshot(s) in {suites} suite(s) no longer match "
               "the output.", at, end, end)
        return
    failures, first, last = {}, None, end
    for at, (i, line) in enumerate(out):
        title = re.fullmatch(r"(?:● |FAIL\s+)(.+ [›>] .+)", line)
        if not title:
            continue
        follow = [text for _, text in out[at + 1:at + 16] if text]
        message = next((text for text in follow[:8] if _EXCEPTION.fullmatch(text)
                        or text.startswith(("thrown: ", "expect("))), None)
        if message is None:
            return
        if "expect(" in message:
            message += "".join(" " + text for text in follow if text.startswith(("Expected", "Received")))
        failures[title[1]] = message.removeprefix('thrown: "')
        first = i if first is None else first
        last = max(last, i)
    text = _describe(failures, count)
    if text is None or len(failures) > count:
        return
    tool_end = next((i for i, line in reversed(out) if i > last and re.fullmatch(r"⎯{10,}.*", line)), last)
    yield "test-runner-reported-error", text, first, end, max(tool_end, end)


def _uncaught(out: Output) -> Iterator[Finding]:
    traceback = None
    for at, (i, line) in enumerate(out):
        if line == "Traceback (most recent call last):":
            traceback = i
        match = _EXCEPTION.fullmatch(line)
        if not match or _OPAQUE.search(line):
            continue
        framed = at + 1 < len(out) and out[at + 1][1].startswith("at ")
        if framed or traceback is not None:
            yield "uncaught-exception", f"The command stopped on an error: {_short(line)}", \
                i if framed else traceback, i, i


def _external(out: Output) -> Iterator[Finding]:
    fatal = [(i, m[1]) for i, line in out if (m := _FATAL.fullmatch(line))]
    if fatal and len({text for _, text in fatal}) == 1:
        at, text = fatal[-1]
        yield "external-access-failed", f"Git failed: {_short(text)}", at, at, at
    said = [(i, line) for i, line in out if not _WRAPPER.fullmatch(line)]
    if said and _NETWORK.search(said[-1][1]) and not any(
            known.search(said[-1][1]) for known in (_LOCAL, _FATAL, _TRANSFER, _EXCEPTION, _PYTEST_RESULT)):
        at, text = said[-1]
        yield "external-access-failed", f"A network request failed: {_short(text)}", at, at, at
    for at, (i, line) in enumerate(out):
        failed = _TRANSFER.fullmatch(line)
        if failed:
            reply = out[at:at + 6]
            status = next(((j, m[1]) for j, text in reply if (m := _HTTP.search(text))), None)
            if status:
                body_end = max((j for j, text in reply if "</" in text), default=0)
                yield ("external-access-failed", f"{_short(failed[1])} The server answered HTTP {status[1]}.",
                       i, status[0], max(status[0], body_end))


def _coverage(out: Output) -> Iterator[Finding]:
    low = [(i, line) for i, line in out if _COVERAGE.fullmatch(line)]
    if not low or any(_PYTEST_TOTAL.fullmatch(line) or _TESTS_FAILED.fullmatch(line) for _, line in out):
        return
    end = max([low[-1][0]] + [i for i, line in out if _PYTEST_DONE.fullmatch(line)])
    text = "; ".join(dict.fromkeys(line for _, line in low[:4]))
    yield "coverage-below-minimum", f"Test coverage is below the required minimum: {text}", low[0][0], low[-1][0], end


def _commands(script: list[str]) -> list[str]:
    stop = next((n for n, line in enumerate(script) if line.startswith("shell: ")), 0)
    return [line for line in script[1:stop] if line]


def _own_message(script: list[str], out: Output) -> Iterator[Finding]:
    """A check whose whole output is its own message: printed just before ``exit 1``, or as annotations."""
    said = [(i, re.sub(r"^##\[(?:error|warning|notice)\]", "", line)) for i, line in out if line]
    commands = _commands(script)
    text = " ".join(line for _, line in said)
    if not said or not commands or _NOT_A_REASON.search(text) or _OPAQUE.search(text):
        return
    if len(commands) == 1 and len(said) <= MAX_CAUSES and all(
            re.match(r"##\[(?:error|warning)\]", line) for _, line in out if line):
        yield ("check-reported-problem", f"The check failed and reported: {_short(text)}", said[0][0], said[-1][0],
               said[-1][0])
        return
    source = "\n".join(commands)
    source = re.sub(r"[;&\s]+(exit [1-9]\d*)\b", r"\n\1", source).splitlines()
    printed = []
    for line in source:
        line = re.sub(r"\s*(?:1?>&2)\s*$", "", re.sub(r"^echo\s+(?:-e\s+)?", "", line)).strip("\"' ")
        line = re.sub(r"^::(?:error|warning|notice)[^:]*::", "", line)
        printed.append(re.compile(re.sub(r"\\\$(?:\\\{\w+\\\}|\w+)", ".*", re.escape(line))))
    if any(not any(p.pattern.strip(".*") and p.fullmatch(line) for p in printed) for _, line in said):
        return
    for n, pattern in enumerate(printed):
        rest = [line for line in source[n + 1:] if not re.fullmatch(r"[A-Z]+", line)]  # end of a here-document
        if pattern.pattern.strip(".*") and pattern.fullmatch(said[-1][1]) and rest and re.match(r"exit [1-9]", rest[0]):
            yield ("check-reported-problem", f"The step's own check stopped it with this message: {_short(text)}",
                   said[0][0], said[-1][0], said[-1][0])
            return


def _nx(script: list[str], out: Output) -> Iterator[Finding]:
    """Nx runs many tasks and marks the failed ones; name them all and explain the first."""
    heads = [(at, m[1]) for at, (_, line) in enumerate(out) if (m := _NX_FAILED.match(line))]
    if len(_commands(script)) != 1:
        return
    at = heads[0][0]
    stop = next((n for n in range(at + 1, len(out)) if out[n][1] == "##[endgroup]"), None)
    if stop is None:
        return
    section = out[at + 1:stop]
    # Tests raise errors on purpose, so only tools that count their own failures are trusted here.
    found = {(rule, text, first, last) for check in (_checker, _pytest, _javascript) for rule, text, first, last, _ in check(section)}
    if len(found) == 1:
        rule, text, first, last = found.pop()
        names = [name.replace('"', "") for _, name in heads]
        lead = f"Nx reported {len(names)} failed tasks ({_short(', '.join(names))}). In the first, " if len(names) > 1 \
            else f"The Nx task {names[0]} failed. "
        yield rule, lead + text, first, last, out[-1][0]


def _build(out: Output) -> Iterator[Finding]:
    for i, line in out:
        if done := _SPHINX.fullmatch(line):
            warnings = [(j, text) for j, text in out if j < i and "WARNING: " in text]
            if warnings:
                first, text = warnings[0]
                yield ("build-reported-errors", f"The Sphinx build treats warnings as errors and reported "
                       f"{done[1]}, starting with {_short(text)}", first, i, i)
    failed = [(i, m[1]) for i, line in out if (m := _BUILD_FAILED.fullmatch(line))]
    missing = [(i, m[1]) for i, line in out if (m := _MISSING_FILE.fullmatch(line))]
    if len({name for _, name in failed}) == 1 and missing:
        names = ", ".join(dict.fromkeys(name for _, name in missing))
        lines = [i for i, _ in failed + missing]
        last = max(lines)
        if out[-1][0] > last:  # the compiler repeats that it stopped
            last = next((i for i, line in out if i == last + 1 and line == "compilation terminated."), last)
        yield ("build-reported-errors", f"Building {failed[0][1]} failed because the compiler could not find "
               f"{_short(names)}.", min(lines), max(lines), last)


_RULES: tuple[Callable[[Output], Iterator[Finding]], ...] = (
    _checker, _pytest, _javascript, _uncaught, _external, _coverage, _build)


def find_tool_errors(log: str) -> list[Mechanism]:
    """Return one mechanism for each failed step that has exactly one explanation."""
    lines = [_clean(line.lstrip("\ufeff")) for line in log.splitlines()]
    found = []
    start = opened = None
    for end, line in enumerate(lines):
        if line.startswith(_STEP):
            start, opened = end, None
        elif start is not None and opened is None and line == "##[endgroup]":
            opened = end
        elif line.startswith("##[group]Attempt ") and opened is not None:
            opened = end  # only the last retry decides the result
        if opened is None or not _END.fullmatch(line):
            continue
        cite = lambda first, last: ((start + 1, start + 1), (first + 1, last + 1), (end + 1, end + 1))  # noqa: E731
        if line.startswith("##[error]Unhandled error: "):
            detail = re.sub(r"^(?:Error: )+", "", line.partition("Unhandled error: ")[2])
            if not _OPAQUE.search(detail):
                found.append(Mechanism("uncaught-exception", f"The script step stopped on an error: {_short(detail)}",
                                       cite(end, end)))
        elif not any(_TOLERATED.search(text) for text in lines[start:opened]):
            out = list(enumerate(lines))[opened + 1:end]
            results = {}
            hooks = any((m := _HOOK.fullmatch(text)) and m[2] == "Failed" for _, text in out)
            script = lines[start:opened]
            if any(_NX_FAILED.match(text) for _, text in out):
                findings = list(_nx(script, out))
            else:
                findings = [item for rule in ((_hook,) if hooks else _RULES) for item in rule(out)]
                if not findings and not hooks:
                    findings = list(_own_message(script, out))
            for name, text, first, last, tool_end in findings:
                if all(_WRAPPER.fullmatch(after) for i, after in out if i > tool_end):
                    results[text] = Mechanism(name, text, cite(first, last))
            if len(results) == 1:
                found.extend(results.values())
        start = opened = None
    return found
