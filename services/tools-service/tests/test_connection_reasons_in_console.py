"""The console's card looks its text up by the reason a call was refused for a missing sign-in, by failure mode: the
gateway gains a reason the console lacks, and the card renders nothing. It reads the console's source, so it sits in a
file of its own, which the check list runs for a change there (make/checks.mk, source-scans)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

from ops_tools.auth import NotLinkedReason


def test_the_console_knows_every_reason_a_call_is_refused_for_a_missing_sign_in() -> None:
    ts = (Path(__file__).resolve().parents[3] / "apps/console/src/lib/types/connections.ts").read_text()
    found = re.search(r"CONNECTION_REQUIRED_REASONS = \[([^\]]*)\]", ts)
    assert found is not None, "lib/types/connections.ts no longer lists CONNECTION_REQUIRED_REASONS"
    assert re.findall(r"'([a-z_]+)'", found.group(1)) == list(get_args(NotLinkedReason))
