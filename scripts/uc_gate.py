#!/usr/bin/env python3
"""The memory gate every target that runs use cases shares: free memory, not swap (macOS swap stays full).

    python3 scripts/uc_gate.py start        exit 75 and a message unless free memory is at least MIN_FREE percent
    python3 scripts/uc_gate.py stop <id>... exit 75 and the ids left when free memory is under STOP_FREE

MIN_FREE defaults to 25 (to start) and STOP_FREE to 15 (to stop between use cases). UC_GATE=off skips both, for a child
run whose parent already gated. UC_FREE_PERCENT overrides what memory_pressure reports, for tests. A machine with no
memory_pressure (not macOS) is let through: the gate cannot measure what it does not have.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

REFUSED = 75  # EX_TEMPFAIL: try again later, distinct from a use case failing


def free_percent() -> int | None:
    if os.environ.get("UC_FREE_PERCENT"):
        return int(os.environ["UC_FREE_PERCENT"])
    try:
        out = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"free percentage:\s*(\d+)%", out)
    return int(found.group(1)) if found else None


def disabled() -> bool:
    return os.environ.get("UC_GATE") == "off"


def threshold(name: str, default: int) -> float:
    return float(os.environ.get(name) or default)


def start_refusal() -> str | None:
    """The message to print when a run must not start, else None."""
    if disabled():
        return None
    free, need = free_percent(), threshold("MIN_FREE", 25)
    if free is not None and free < need:
        return f"gate: free memory {free}% is under {need:g}% (MIN_FREE); not starting"
    return None


def stop_refusal(left: list[str]) -> str | None:
    """The message to print when the run must stop before the next use case, else None."""
    if disabled() or not left:
        return None
    free, need = free_percent(), threshold("STOP_FREE", 15)
    if free is not None and free < need:
        return f"gate: free memory {free}% is under {need:g}% (STOP_FREE); stopped, left: {' '.join(left)}"
    return None


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("start", "stop"):
        print(__doc__, file=sys.stderr)
        return 2
    message = start_refusal() if argv[0] == "start" else stop_refusal(argv[1:])
    if message:
        print(message, file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
