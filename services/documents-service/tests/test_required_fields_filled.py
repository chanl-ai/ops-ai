"""Confirm of a read, by failure mode: a read no model reply answered confirmed with its required fields empty, or kept
from being confirmed after a person typed them; a required list or group counted filled by a row with nothing in it; a
read the model answered held without the team choosing so, or not held when it did; the refusal told apart from a stale
revision only by its wording. models-service is faked at HTTP as in test_incomplete_replies.

The team's choice is read through `extractor.required_policy` (`mode(tenant, team) -> "unfinished" | "every"`)."""

from __future__ import annotations

from typing import Any

import httpx

from .conftest import OPS, Make
from .test_extractions import GOOD, NOTICE, Floor
from .test_incomplete_replies import Replies, cut, read, whole

LISTED = [
    {"key": "invoice", "type": "text", "required": True},
    {
        "key": "line_items",
        "type": "list",
        "required": True,
        "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
    },
    {"key": "po", "type": "text"},
]


class Mode:
    """The team's confirmNeedsRequired."""

    def __init__(self, held: str) -> None:
        self.held = held

    async def mode(self, tenant: str, team: str) -> str:
        return self.held


def answer(r: httpx.Response) -> tuple[int, str | None, Any]:
    """What a call came to: its status, the error's code and the keys it names; (200, None, None) for one that went."""
    error: dict[str, Any] = r.json().get("error") or {}
    details: dict[str, Any] = error.get("details") or {}
    return r.status_code, error.get("code"), details.get("fields")


async def test_a_read_no_reply_answered_is_confirmed_only_after_every_required_field_has_a_value(make: Make) -> None:
    models = Replies(cut(), cut())
    s = make(models.service(), Floor())
    async with s.client as c:
        unfinished = await read(c, await s.stored(NOTICE), fields=LISTED)
        base, rev = f"/v1/documents/extractions/{unfinished['id']}", unfinished.get("revision", 0)

        async def confirm(revision: int) -> httpx.Response:
            return await c.post(f"{base}/confirm", json={"paths": ["po"], "revision": revision}, headers=OPS)

        async def change(method: str, route: str, **body: Any) -> int:
            r = await c.request(method, f"{base}{route}", json={**body, "revision": rev}, headers=OPS)
            assert r.status_code == 200, r.text
            return r.json()["data"]["revision"]

        # Any confirm is refused, whatever paths it names, and it names every empty required field.
        assert answer(await confirm(rev)) == (409, "required_fields_empty", ["invoice", "line_items"])
        rev = await change("PATCH", "/fields/invoice", value="NWF-88213")
        assert answer(await confirm(rev)) == (409, "required_fields_empty", ["line_items"])
        # A row with nothing in it leaves the list empty; a list has a value when a leaf under it does.
        rev = await change("POST", "/rows", list="line_items", index=0, cells={"description": " ", "amount": None})
        assert answer(await confirm(rev)) == (409, "required_fields_empty", ["line_items"])
        before = rev
        rev = await change("PATCH", "/fields/line_items", path="line_items[0].amount", value="1,940.00")
        assert answer(await confirm(rev)) == (200, None, None)
        # A stale revision is still told apart from this refusal by its code.
        assert answer(await confirm(before))[:2] == (409, "conflict")


async def test_a_read_the_model_answered_is_held_for_its_required_fields_only_when_the_team_chose_every(
    make: Make,
) -> None:
    gap = {**GOOD, "amount": {"value": None, "quote": None, "page": None}}
    seen: dict[str, tuple[int, str | None, Any]] = {}
    for chose in ("unfinished", "every"):
        s = make(Replies(whole(gap)).service(), Floor())
        s.extractor.required_policy = Mode(chose)  # pyright: ignore[reportAttributeAccessIssue]
        async with s.client as c:
            answered = await read(c, await s.stored(NOTICE))
            r = await c.post(
                f"/v1/documents/extractions/{answered['id']}/confirm",
                json={"paths": ["invoice"], "revision": answered.get("revision", 0)},
                headers=OPS,
            )
        seen[chose] = answer(r)
    # By default a read the model answered is confirmed as it is; a team that chose every is held for what is missing.
    assert seen == {"unfinished": (200, None, None), "every": (409, "required_fields_empty", ["amount"])}, seen
