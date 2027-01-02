"""docs/usecases/lib/fake_client.py: a script's own calls reach a fake by its name and take its certificate alone."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

from fake_bank_https import HOST, fake_bank
from fake_client import fake_client


def test_a_script_talks_only_to_the_fake_whose_certificate_it_was_given() -> None:
    with fake_bank() as bank, fake_bank() as other:
        with fake_client(bank.settings, HOST, timeout=10) as client:
            assert client.get("/v1/accounts/CHQ-1").json()["accountId"] == "CHQ-1"
        assert bank.received[0]["headers"]["Host"] == HOST
        swapped = bank.settings | {"OPS_EGRESS_CA_FILE": str(other.ca_file)}
        with (
            fake_client(swapped, HOST, timeout=10) as client,
            pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
        ):
            client.get("/v1/accounts/CHQ-1")
        assert len(bank.received) == 1
