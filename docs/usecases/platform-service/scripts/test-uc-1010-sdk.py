"""uc-1010, sdk layer. Replace this body with the steps from the use case doc. Name each check by its step, such as
"1 the list opens". Steps go through the public SDK only; a step that cannot is an Open step in the doc, never a helper here."""

from __future__ import annotations

import sys
from pathlib import Path

from usecase_harness import check, finish

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "sdk" / "python" / "src"))
from ops_ai import OpsAI  # noqa: E402,F401  (see test-uc-092-sdk.py for connecting to this run's services)

check("1 script written", False, "uc-1010 has no steps yet")
finish()
