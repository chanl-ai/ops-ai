"""A list route's filters are declared in the OpenAPI document. The gate over the document itself is tested in
ops_service_kit (test_openapi_gate) and runs on the committed one in `make verify`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import check_openapi  # pyright: ignore[reportMissingImports]


@pytest.fixture(scope="module")
def doc() -> dict[str, Any]:
    return check_openapi.document()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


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
