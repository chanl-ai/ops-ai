"""A list route's filters are declared in the OpenAPI document, and a failed call's code that failure-codes.json lacks
is a finding. The gate over the document itself is tested in ops_service_kit (test_openapi_gate) and runs on the
committed one in `make verify`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from ops_agents.api.error_words import UNKNOWN, WORDS

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import check_openapi  # pyright: ignore[reportMissingImports]


@pytest.fixture(scope="module")
def doc() -> dict[str, Any]:
    return check_openapi.document()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def test_a_code_the_committed_list_lacks_is_a_finding(doc: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(WORDS, "A_NEW_CODE", UNKNOWN)
    found = check_openapi.problems(doc)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert "failure-codes.json differs" in "\n".join(found)  # pyright: ignore[reportUnknownArgumentType]


@pytest.mark.parametrize(
    ("path", "names"),
    [
        ("/v1/agents", {"availability", "teamId"}),
        ("/v1/skills", {"status", "ownerTeam", "origin", "loading"}),
    ],
)
def test_a_lists_filters_are_named_in_the_document(doc: dict[str, Any], path: str, names: set[str]) -> None:
    # A filter read from the query but not declared has no argument in the generated SDKs, so the console can't send it.
    declared = {p["name"] for p in doc["paths"][path]["get"].get("parameters", []) if p["in"] == "query"}
    assert names <= declared, f"{path}: {sorted(names - declared)} not declared"
