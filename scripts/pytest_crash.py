#!/usr/bin/env python3
"""What a log of pytest -v holds about a test process that crashed: Python's reason, the stacks and the test.

    python3 scripts/pytest_crash.py [--name] <log>     --name prints the test alone, the stacks being on screen already

Prints nothing for a run that did not crash, and exits 0 either way: the run's own status stays the step's."""

from __future__ import annotations

import re
import sys
from pathlib import Path

FATAL = "Fatal Python error"
# Lines of a stack dump shown from the reason on, and from the crashing thread on where other threads fill those.
SHOWN, CURRENT = 60, 20
STATUS = r"(?:PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS|RERUN)"
# A test's line as it starts, `tests/a.py::test_x[an id] `, with its result or a crash written after it.
STARTED = re.compile(rf"^(\S+\.py::.*?)(?: ({STATUS})\b.*| *{FATAL}.*| *)$")
# pytest-xdist names the test of each worker that died, and reports a result as `[gw0] [ 5%] PASSED <test>`.
DIED = re.compile(r"""[Ww]orker '?(gw\d+)'? crashed while running (['"])(.+)\2""")
# pytest's closing line, and the sections it prints once the tests are over, which name tests again.
FINISHED = re.compile(r"^=+ .*\b(?:passed|failed|errors?|skipped|deselected)\b.* in [\d.]+s")
OVER = re.compile(r"^=+ (?:ERRORS|FAILURES|PASSES|warnings summary|short test summary info|slowest .*) =+$")
REPORTED = re.compile(rf"^\[gw\d+\] \[ *\d+%\] {STATUS} (.+?) *$")


def crashes(lines: list[str]) -> list[int]:
    """Where this run's own crash is written. In a run that reached its closing line, a reason printed before it came
    from a test (a process of its own that died), except where pytest-xdist says a worker crashed."""
    at = [i for i, line in enumerate(lines) if FATAL in line]
    if any(DIED.search(line) for line in lines):
        return at
    closed = max((i for i, line in enumerate(lines) if FINISHED.match(line)), default=-1)
    return [i for i in at if i > closed]


def stacks(lines: list[str]) -> list[str]:
    out: list[str] = []
    for start in crashes(lines):
        shown = [lines[start][lines[start].index(FATAL) :], *lines[start + 1 : start + SHOWN]]
        if not any(line.startswith("Current thread") for line in shown):
            rest = lines[start + SHOWN :]
            at = next((i for i, line in enumerate(rest) if line.startswith("Current thread")), None)
            if at is not None:
                shown += ["  ...", *rest[at : at + CURRENT]]
        out += shown
    return out


def tests(lines: list[str]) -> list[str]:
    """Which test the crash took, one line for each."""
    if died := [found for line in lines for found in DIED.findall(line)]:
        named = {worker: test for worker, _quote, test in died}
        return [f"crashed while running, worker {worker}: {test}" for worker, test in named.items()]
    ran = next((i for i, line in enumerate(lines) if OVER.match(line)), len(lines))
    started = [(i, found) for i, line in enumerate(lines[:ran]) if (found := STARTED.match(line))]
    if not started:
        return ["crashed: no test had started"]
    if any(line.startswith(("[gw", "created: ")) for line in lines):
        done = {found[1] for line in lines if (found := REPORTED.match(line))}
        open_ = [found[1] for _, found in started if found[1] not in done]
        return [f"crashed; started with no result: {test}" for test in dict.fromkeys(open_)]
    at, last = started[-1]
    later = next((line.split()[0] for line in lines[at + 1 :] if re.match(rf"{STATUS}\b", line)), None)
    if result := last[2] or later:
        return [f"crashed; the last test started had its result ({result}), so the crash came after it: {last[1]}"]
    return [f"crashed; the last test started has no result: {last[1]}"]


def main(argv: list[str]) -> int:
    log = Path(argv[-1])
    lines = log.read_text(errors="replace").splitlines() if log.is_file() else []
    if crashes(lines):
        print("\n".join([*([] if "--name" in argv else stacks(lines)), *tests(lines)]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
