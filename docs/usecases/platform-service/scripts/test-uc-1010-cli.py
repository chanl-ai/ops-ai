"""uc-1010, cli layer. Replace this body with the steps from the use case doc. Name each check by its step, such as
"1 the list opens". Steps go through the public CLI only; a step that cannot is an Open step in the doc, never a helper here."""

from __future__ import annotations

import subprocess  # noqa: F401  (run the command a person types, as test-uc-568-cli.py does)

from usecase_harness import check, finish

check("1 script written", False, "uc-1010 has no steps yet")
finish()
