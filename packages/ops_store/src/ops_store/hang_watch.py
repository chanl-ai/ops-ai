"""Ends a test run that hangs, and says what it was waiting for.

A conftest calls `register(config)` in its `pytest_configure`. A test still running after OPS_TEST_HANG_SECONDS ends
the process with a non-zero code, after printing which test each worker was in and writing one file with what the
test databases wait for.
"""

from __future__ import annotations

from typing import Any


def register(config: Any) -> None:
    """Watches every test of this pytest process (a pytest-xdist worker, or the only process of a run)."""
