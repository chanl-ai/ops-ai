"""The name a use case script gives one run of itself: unique per run and never digits only, because the product masks
a bare run of 8 to 17 digits as an account number (ops_pii) and a script then no longer finds its own subject line."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from ops_pii import mask

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "docs" / "usecases" / "lib"))

import usecase_harness as harness  # noqa: E402

# A run named by the first 8 or more characters of a random hex id alone: about one run in forty of an 8-character one
# is all digits. A shorter one is too short to be masked.
HEX_ALONE = re.compile(r"^RUN\s*=\s*(?:uuid\.)?uuid4\(\)\.hex\[:(?:[89]|\d{2,})\]", re.M)


def test_no_use_case_script_names_its_run_by_random_hex_alone() -> None:
    found = [
        str(path.relative_to(ROOT))
        for path in sorted((ROOT / "docs" / "usecases").rglob("*.py"))
        if HEX_ALONE.search(path.read_text())
    ]
    assert not found, f"name the run with usecase_harness.run_prefix(): {found}"


def test_a_run_name_whose_random_part_is_all_digits_is_not_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness.os, "urandom", lambda n: bytes([0x12, 0x34])[:n])
    run = harness.run_prefix()
    assert run.endswith("1234"), run
    subject = f"Notice of garnishment {run}"
    assert mask(subject) == subject
    assert mask("Notice of garnishment 12345678") != "Notice of garnishment 12345678"
