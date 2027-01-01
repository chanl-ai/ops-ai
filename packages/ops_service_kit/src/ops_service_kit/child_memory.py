# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""How much memory a child process holds, for a parent that stops it past a limit."""

from __future__ import annotations

import os
import subprocess
import sys


def resident(pid: int) -> int:
    """The process's resident memory in bytes; 0 once it is gone. Read from /proc on Linux, ps elsewhere."""
    try:
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid}/statm") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=1, check=False
        ).stdout
        return int(out.strip() or 0) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0
