"""Conservative rules for immediate failure mechanisms stated in CI logs."""

from __future__ import annotations

import re
from .log_parser import _clean
from .step_evidence import VERSION as STEP_VERSION, _EXIT, _TIMESTAMP, _time, link_failed_step
from .terminal_evidence import NONZERO_EXIT, Mechanism, find_terminal_mechanisms

RULE_VERSION = STEP_VERSION + "+direct-log-4+tool-errors-2"

_CHECKBOX = re.compile(r"""##\[error\]The ['"]([^'"\n]{1,120})['"] checkbox in the (.{1,80}) must be checked\.?""")
_REQUIRED_JOB_FAILURE = re.compile(r"(?:📝|❌) (.{1,180}) → (?:❌|🔴) failure \[required to succeed\]")
_PYTHON_UNAVAILABLE = re.compile(
    r"##\[error\]The version '([\w.+-]{1,40})' with architecture '([\w-]{1,20})' "
    r"was not found for ([\w. -]{1,80})\."
)
_MYPY_START = re.compile(r"(\S{1,240}\.py:\d+(?::\d+)?): error: (Incompatible types in assignment .+)")
_MYPY_ASSIGNMENT = re.compile(
    r'Incompatible types in assignment \(expression has type "([^"]+)", '
    r'base class "([^"]+)" defined the type as "([^"]+)"\)(?:\s+\[assignment\])?'
)
_MYPY_EXIT = re.compile(r".*\bexit [1-9]\d*\b.*>\s*(?:\S*/)?mypy(?:\s.*)?")
_SPHINX_EXIT = re.compile(r".*\bexit [1-9]\d*\b.*>\s*(?:\S*/)?sphinx-build\s+(.+?)\s+pid=\d+")
_BROKEN_LINK = re.compile(r".+:\d+: WARNING: broken link: \S.*")
_PYTEST_FAILURES = re.compile(r"=+\s+FAILURES\s+=+")
_PYTEST_CASE = re.compile(r"_+\s+(\w+)\s+_+")
_EXPECTED_EXCEPTION = re.compile(r"with pytest\.raises\(([\w.]+)(?:,\s*.+)?\):")
_ACTUAL_EXCEPTION = re.compile(r"E\s+([\w.]+):\s+(.{1,240})")
_SINGLE_FAILURE = re.compile(r"=+\s+1 failed(?:,.*)?\s+in [\d.]+s\s+=+")


def summarized_failed_jobs(log: str) -> set[str]:
    """Recognize a status job that only relays the result of required jobs."""
    lines = [_clean(line) for line in log.splitlines()]
    headers = [i for i, line in enumerate(lines) if line.startswith(
        "# ❌ Some of the required to succeed jobs failed")]
    if len(headers) != 1:
        return set()
    start = headers[0]
    end = next((i for i in range(start + 1, min(len(lines), start + 40))
                if NONZERO_EXIT.fullmatch(lines[i])), None)
    if end is None:
        return set()
    return {match[1].casefold() for line in lines[start:end]
            if (match := _REQUIRED_JOB_FAILURE.fullmatch(line))}


def _pytest_mismatch(lines: list[str], final: int) -> Mechanism | None:
    start = max(0, final - 100)
    section = next((i for i in range(final - 1, start - 1, -1)
                    if _PYTEST_FAILURES.fullmatch(lines[i])), None)
    if section is None:
        return None
    tests = [i for i in range(section + 1, final) if _PYTEST_CASE.fullmatch(lines[i])]
    if len(tests) != 1:
        return None
    test = tests[0]
    expected = [(i, match) for i in range(test + 1, final)
                if (match := _EXPECTED_EXCEPTION.fullmatch(lines[i]))]
    actual = [(i, match) for i in range(test + 1, final)
              if (match := _ACTUAL_EXCEPTION.fullmatch(lines[i]))]
    if len(expected) != 1 or len(actual) != 1:
        return None
    exp_at, exp = expected[0]
    act_at, act = actual[0]
    wanted, got = exp[1], act[1]
    if (exp_at >= act_at or wanted.rsplit(".", 1)[-1] == got.rsplit(".", 1)[-1]
            or not lines[exp_at + 1].startswith(">")):
        return None
    name = _PYTEST_CASE.fullmatch(lines[test])[1]
    raised_at = act_at
    if re.match(r"^>\s+raise\s+", lines[act_at - 1]):
        raised_at -= 1
        if re.match(r"^if\s+.+:$", lines[raised_at - 1]):
            raised_at -= 1
    return Mechanism("pytest-exception-mismatch",
                     f"{name} expected {wanted}, but the call raised {got}: {act[2]}.",
                     ((test + 1, test + 1), (exp_at + 1, exp_at + 2),
                      (raised_at + 1, act_at + 1), (final + 1, final + 1)))


def find_direct_mechanism(log: str) -> Mechanism | None:
    """Return one corroborated mechanism, or abstain on missing or competing evidence."""
    if step := link_failed_step(log):
        return Mechanism(
            "step-diagnostic-exit",
            f"Step {step.command} failed: {step.diagnostic}",
            ((step.start, step.start), (step.diagnostic_start, step.diagnostic_start),
             (step.terminal, step.terminal)),
        )
    lines = [_clean(line.lstrip("\ufeff")) for line in log.splitlines()]
    matches = list(find_terminal_mechanisms(lines))
    step_start = None
    setup_python = False
    for i, line in enumerate(lines):
        number = i + 1
        if line.startswith("##[group]Run "):
            step_start = number
            setup_python = line.startswith("##[group]Run actions/setup-python@")

        check = _CHECKBOX.fullmatch(line)
        if check and i + 1 < len(lines) and NONZERO_EXIT.fullmatch(lines[i + 1]):
            matches.append(Mechanism("required-checkbox",
                                     f"The {check[2]} failed because the required {check[1]} "
                                     "checkbox was unchecked.",
                                     ((number, number + 1),)))

        missing = _PYTHON_UNAVAILABLE.fullmatch(line)
        if missing and setup_python and step_start is not None and number - step_start <= 60:
            matches.append(Mechanism("setup-python-unavailable",
                                     f"setup-python could not find Python {missing[1]} "
                                     f"({missing[2]}) for {missing[3]}.",
                                     ((step_start, step_start), (number, number))))

        mypy = _MYPY_START.fullmatch(line)
        if mypy:
            detail, last = mypy[2], number
            if not _MYPY_ASSIGNMENT.fullmatch(detail) and detail.endswith("expression has") and i + 1 < len(lines):
                detail += " " + lines[i + 1]
                last += 1
            types = _MYPY_ASSIGNMENT.fullmatch(detail)
            terminal = next((j + 1 for j in range(last, min(len(lines), last + 12))
                             if _MYPY_EXIT.fullmatch(lines[j])), None)
            summary = next((j + 1 for j in range(last, terminal - 1)
                            if lines[j].startswith("Found 1 error in 1 file ")), None) if terminal else None
            if types and summary is not None:
                matches.append(Mechanism("mypy-incompatible-override",
                                         f"mypy rejected an assignment at {mypy[1]} because its type "
                                         f"{types[1]} is incompatible with {types[2]}'s declared {types[3]}.",
                                         ((number, last), (summary, terminal))))

        sphinx = _SPHINX_EXIT.fullmatch(line)
        if sphinx and re.search(r"(?:^|\s)-W(?:\s|$)", sphinx[1]) and re.search(
                r"(?:^|\s)-b\s+linkcheck(?:\s|$)", sphinx[1]):
            broken = [j + 1 for j in range(max(0, i - 80), i) if _BROKEN_LINK.fullmatch(lines[j])]
            if broken:
                matches.append(Mechanism("sphinx-linkcheck-warnings",
                                         "Sphinx linkcheck reported broken documentation links and failed "
                                         "because -W treats warnings as errors.",
                                         ((broken[0], broken[0]), (broken[-1], number))))

        if _SINGLE_FAILURE.fullmatch(line):
            mismatch = _pytest_mismatch(lines, i)
            if mismatch:
                matches.append(mismatch)

    return matches[0] if len(matches) == 1 else None


def explains_failed_step(log: str, steps: list[dict], mechanism: Mechanism) -> bool:
    """Reject a mechanism from a step that did not fail the job (e.g. continue-on-error).

    With usable step times, the mechanism must end inside the one failed step and only
    that step's errors compete with it. Without them, any other failure in the log does.
    """
    raw = [line.lstrip("\ufeff") for line in log.splitlines()]
    lines = [_clean(line) for line in raw]
    first = min(start for start, _ in mechanism.spans) - 1
    end = max(last for _, last in mechanism.spans) - 1
    for i in range(end, len(lines)):
        if i > end and lines[i].startswith("##[group]Run "):
            break
        if _EXIT.fullmatch(lines[i]):
            end = i
            break

    def moment(index: int):
        stamp = _TIMESTAMP.fullmatch(raw[index])
        value = _time(stamp[1]) if stamp else None
        return value[0] if value else None

    failed = [step for step in steps if step["conclusion"] == "failure"]
    window = None
    if len(failed) == 1 and (ended := moment(end)):
        opened, closed = _time(failed[0].get("started_at")), _time(failed[0].get("completed_at"))
        if opened and closed:
            window = opened[0], closed[0] + closed[1]
            if not window[0] <= ended < window[1]:
                return False
    for i, line in enumerate(lines):
        if first <= i <= end or not (_EXIT.fullmatch(line) or (i > end and line.startswith("##[error]"))):
            continue
        at = moment(i)
        if window is None or at is None or window[0] <= at < window[1]:
            return False
    return True
