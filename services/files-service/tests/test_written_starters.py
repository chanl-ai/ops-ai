# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The two templates as a team gets them: imported, composed and made into documents through the routes a person's press
goes through. By failure mode: a template, or a template without one of its passages, is refused by the route that makes
the document, so "Use template" fails for that choice; the loan proposal a team gets is not built like the approved
example, so its pages break elsewhere and its tables and charts stand differently.

The example is compared by its structure alone (`fixtures/loan-proposal.json`): a template words every sentence for any
lender, so the words differ on purpose."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, edited, read
from tests.test_written_access import _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_templates import (
    ADMIN,
    LOAN,
    REPORT,
    VIEWER,
    _compose,  # pyright: ignore[reportPrivateUsage]
    _one,  # pyright: ignore[reportPrivateUsage]
    _seeded,  # pyright: ignore[reportPrivateUsage]
)

client = test_api.client

EXAMPLE = Path(__file__).parent / "fixtures" / "loan-proposal.json"
# What the test reads of a part, where the example names it.
TABLE = ("align", "totalRow", "columnWidths")


async def _picked(c: httpx.AsyncClient, template: str) -> tuple[int, list[dict[str, Any]]]:
    r = await _one(c, template)
    assert r.status_code == 200, f"{template}: {r.status_code} {r.text[:200]}"
    return _data(r)["version"], _data(r)["options"]


async def _made(c: httpx.AsyncClient, template: str, version: int, ticked: list[str], title: str) -> dict[str, Any]:
    """Compose, then make the document from the composed body unchanged, as the dialog does."""
    composed = await _compose(c, template, version=version, title=title, options=ticked)
    assert composed.status_code == 200, (template, ticked, composed.text[:300])
    made = await c.post(WRITTEN, json=_data(composed), headers=OPS)
    assert made.status_code == 201, (template, ticked, made.text[:300])
    return _data(made)


def _notes(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [x for x in item["toFill"]["items"] if x["kind"] == "note"]


def _built(part: dict[str, Any], names: set[str]) -> dict[str, Any]:
    """One stored part as the example's file writes one, with only the settings in `names`."""
    attrs: dict[str, Any] = part.get("attrs") or {}
    said: dict[str, Any] = {"kind": part["kind"], "column": part.get("column")}
    if part["kind"] == "heading":
        said["level"] = part["level"]
    if part["kind"] == "text":
        said["style"] = "callout" if attrs.get("style") == "callout" else None
    if part["kind"] == "table":
        said["columns"] = len(part["columns"])
        said |= {name: attrs.get(name) for name in TABLE if name in names}
    if part["kind"] == "columns":
        said["widths"] = attrs.get("widths")
    return said


def _wanted(part: dict[str, Any]) -> dict[str, Any]:
    said = {k: v for k, v in part.items() if k != "says"}
    return {"column": None, **({"style": None} if part["kind"] == "text" else {}), **said}


async def test_every_template_is_made_with_each_option_on_and_off(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        await _seeded(c)
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        offered = 0
        for template in (LOAN, REPORT):
            version, options = await _picked(c, template)
            every = [o["id"] for o in options]
            offered += len(every)
            whole = await _made(c, template, version, every, f"All of {template}")
            full = await read(c, whole["id"])
            assert (full["title"], len(_notes(full))) == (f"All of {template}", 1), template
            assert full["toFill"]["count"] == whole["toFill"]["count"] >= 1, template
            for left_out in every:
                rest = [o for o in every if o != left_out]
                less = await read(c, (await _made(c, template, version, rest, f"No {left_out}"))["id"])
                # The passage is gone, the note is not, and nothing it alone asked for is still asked for.
                assert len(less["pieces"]) <= len(full["pieces"]), (template, left_out)
                assert less["toFill"]["count"] <= full["toFill"]["count"], (template, left_out)
                assert (len(less["pieces"]), less["toFill"]["count"]) != (
                    len(full["pieces"]),
                    full["toFill"]["count"],
                ), f"{template}: leaving out {left_out} changed neither the parts nor what is left to fill in"
                assert len(_notes(less)) == 1, (template, left_out)
        assert offered >= 5, "the loan proposal offers five passages"


async def test_the_loan_proposal_becomes_the_approved_example(client: Client, tenant: str) -> None:
    example: list[dict[str, Any]] = json.loads(EXAMPLE.read_text())["parts"]
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        await _seeded(c)
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        version, options = await _picked(c, LOAN)
        ticked = [o["id"] for o in options if o["on"]]
        new = await _made(c, LOAN, version, ticked, "Loan proposal for Alder Street Bakery LLC")
        (note,) = _notes(new)
        gone = [{"op": "delete", "id": part} for part in note["pieceIds"]]
        await edited(c, new["id"], gone, base=new["revision"])
        item = await read(c, new["id"])

        # The example's main terms are one block of rows. A passage that adds rows to them may be a block of its own
        # straight after, so rows that follow rows are read as one block.
        stored: list[dict[str, Any]] = item["pieces"]
        parts = [
            p
            for before, p in zip([{}, *stored], stored, strict=False)
            if (before.get("kind"), p["kind"]) != ("facts", "facts")
        ]
        assert len(stored) - len(parts) <= 2, (
            "only the two passages on payments and security add rows to the main terms"
        )
        assert [p["kind"] for p in parts] == [p["kind"] for p in example]
        assert [p["kind"] for p in parts].count("pageBreak") == 5, "six pages"
        for at, (part, like) in enumerate(zip(parts, example, strict=True)):
            assert _built(part, set(like)) == _wanted(like), f"part {at + 1}, {like.get('says', like['kind'])}"
        # The two charts stand in the columns block, one in each half.
        block = next(p for p in parts if p["kind"] == "columns")
        beside = [(p["kind"], p.get("column")) for p in parts if p.get("parent") == block["id"]]
        assert beside == [("chart", 0), ("chart", 1)]
