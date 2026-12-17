"""A change that makes a tool ask more often applies at once; only a change that makes it ask less goes to Security.
By failure mode: a stricter save sent to Security (and so lost for days), a looser one skipping it, a team's own entry
for the tool hiding a loosening, one save carrying both, a stricter save lost or refused around a review, the wrong
person changing it, and an at-once change that leaves no audit entry or that running agents keep ignoring. Driven
through the real routes and the real gateway, with the team's switch held by a fake that asks a reviewer."""

# Helpers shared with test_tool_approval_mode.py.
# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.store.modules import ModuleStore, service_outbox

from . import test_tool_approval_mode as approval
from .conftest import Api, service_headers
from .test_provisioned_records import tools  # noqa: F401  # pyright: ignore[reportUnusedImport] - a fixture
from .test_tool_approval_mode import ADDRESS, MOD, TeamAsksReviewer, _changes, _grantable, _op, _published_as, _set

# The fixtures this file shares with test_tool_approval_mode.py.
asking = approval.asking
team = approval.team

NONE = {"approvalMode": "none"}
FOLLOW_APP = {"approvalMode": None}
REVIEWER = {"approvalMode": "reviewer"}


async def _detail(api: Api) -> dict[str, Any]:
    return dict((await api.call("GET", MOD)).json()["data"])


async def _stored(engine: AsyncEngine, tenant: str) -> dict[str, Any]:
    stored = await ModuleStore(engine).get(tenant, "mod_core_banking")
    assert stored is not None
    return dict(stored)


async def _team_headers(engine: AsyncEngine, tenant: str) -> dict[str, str]:
    """The calling service's token with the module's team: a read by tool name with no team sees workspace
    tools only."""
    return service_headers(tenant, team=(await _stored(engine, tenant))["team_id"])


async def _call(api: Api, key: str) -> httpx.Response:
    body = {"tool": "update_address", "input": ADDRESS, "key": key, "runContext": {"act": "test"}}
    return await api.client.post("/v1/calls", json=body, headers=await api.run_headers("update_address"))


@pytest.mark.parametrize(
    ("start", "body"),
    [
        (NONE, {"requiresApproval": True}),
        (NONE, REVIEWER),
        (FOLLOW_APP, {"approvers": 2}),
    ],
    ids=["flag", "mode", "two-approvers"],
)
async def test_making_a_tool_ask_first_is_live_with_nothing_for_security(
    asking: Api, engine: AsyncEngine, tenant: str, start: dict[str, Any], body: dict[str, Any]
) -> None:
    await _published_as(asking, "update_address", start)
    published = (await _detail(asking))["version"]
    saved = await _set(asking, "update_address", body)
    assert saved["pendingChanges"] == [] and saved["version"] == published, saved["pendingChanges"]
    assert (await _op(asking, "update_address"))["approvalMode"] == "reviewer"
    mine = (await _grantable(asking, engine))["update_address"]
    assert (mine["answer"], mine["requiresApproval"]) == ("reviewer", True), mine
    assert (await _stored(engine, tenant))["baseline"] is None, "nothing staged, so nothing to keep a baseline for"
    publish = await asking.call("POST", f"{MOD}/versions", json={"note": "Ask first"})
    assert publish.status_code == 400 and "There are no changes to publish." in publish.text, publish.text


@pytest.mark.parametrize(
    ("start", "after", "at_once"),
    [
        (REVIEWER, {"approvalMode": "person"}, False),
        (FOLLOW_APP, {"approvalMode": "person"}, False),
        (FOLLOW_APP, NONE, False),
        ({"approvalMode": "person"}, FOLLOW_APP, False),
        (NONE, {"approvalMode": "person"}, True),
        (NONE, FOLLOW_APP, True),
        (FOLLOW_APP, REVIEWER, True),
        ({"approvalMode": "person"}, REVIEWER, True),
    ],
    ids=[
        "reviewer-to-person",
        "app-to-person",
        "app-to-none",
        "person-to-app",
        "none-to-person",
        "none-to-app",
        "app-to-reviewer",
        "person-to-reviewer",
    ],
)
async def test_only_a_change_that_asks_less_waits_for_security(
    asking: Api, engine: AsyncEngine, start: dict[str, Any], after: dict[str, Any], at_once: bool
) -> None:
    if start != REVIEWER:  # the seed's tool already asks a reviewer
        await _published_as(asking, "update_address", start)
    answer_before = (await _grantable(asking, engine))["update_address"]["answer"]
    saved = await _set(asking, "update_address", after)
    if at_once:
        assert saved["pendingChanges"] == [], saved["pendingChanges"]
        return
    assert [c["major"] for c in _changes(saved, "update_address")] == [True], saved["pendingChanges"]
    assert (await _grantable(asking, engine))["update_address"]["answer"] == answer_before, "calls keep the old answer"
    review = await asking.call("POST", f"{MOD}/versions", json={"note": "Ask less"})
    assert review.json()["data"]["versions"][0]["status"] == "in_review", review.text[:300]


async def test_discarding_returns_the_tool_to_the_stricter_answer_saved_before(asking: Api) -> None:
    await _published_as(asking, "update_address", FOLLOW_APP)
    await _set(asking, "update_address", REVIEWER)
    await _set(asking, "update_address", NONE)
    assert (await _op(asking, "update_address"))["approvalMode"] == "none"
    discarded = await asking.call("DELETE", f"{MOD}/pending-changes")
    assert discarded.status_code == 200, discarded.text
    assert (await _op(asking, "update_address"))["approvalMode"] == "reviewer"
    assert discarded.json()["data"]["pendingChanges"] == []


async def test_one_to_two_approvers_applies_at_once_and_two_to_one_is_reviewed(
    asking: Api, engine: AsyncEngine, tenant: str
) -> None:
    saved = await _set(asking, "update_address", {"approvers": 2})
    assert saved["pendingChanges"] == [] and (await _op(asking, "update_address"))["approvers"] == 2
    publish = await asking.call("POST", f"{MOD}/versions", json={"note": "Two approvers"})
    assert publish.status_code == 400, publish.text
    back = await _set(asking, "update_address", {"approvers": 1})
    assert [c["major"] for c in back["pendingChanges"]] == [True], back["pendingChanges"]
    # The console reads which setting is staged and to what, not the detail text.
    assert [(c["field"], c["staged"]) for c in _changes(back, "update_address")] == [("approvers", 1)], back
    # Calls keep needing two approvers until Security approves one.
    policy = await asking.client.get("/v1/tools/update_address", headers=await _team_headers(engine, tenant))
    assert policy.json()["data"]["approval"]["approvers"] == 2


async def test_a_teams_own_entry_for_the_tool_does_not_hide_a_loosening(asking: Api, team: TeamAsksReviewer) -> None:
    await _published_as(asking, "update_address", NONE)
    team.by_app["tool:update_address"] = {"answer": "reviewer"}  # the team's answer is already "ask a reviewer"
    tightened = await _set(asking, "update_address", REVIEWER)
    assert tightened["pendingChanges"] == [], "the row got stricter, whatever the team answers"
    loosened = await _set(asking, "update_address", NONE)
    assert [c["major"] for c in _changes(loosened, "update_address")] == [True], loosened["pendingChanges"]
    review = await asking.call("POST", f"{MOD}/versions", json={"note": "Run unattended"})
    assert review.json()["data"]["versions"][0]["status"] == "in_review", review.text[:300]


async def test_one_save_with_a_tightening_and_a_loosening_stages_only_the_loosening(
    asking: Api, engine: AsyncEngine, tenant: str
) -> None:
    await _published_as(asking, "transfer_funds", {"approvers": 1, "approvalMode": None})
    op = await _op(asking, "transfer_funds")
    raised = float(op["amountMax"]) + 1000
    saved = await _set(asking, "transfer_funds", {"approvalMode": "reviewer", "amountMax": raised})
    staged = [(c["operation"], c["detail"], c["major"]) for c in saved["pendingChanges"]]
    assert len(staged) == 1 and staged[0][0] == "transfer_funds" and "Amount limit" in staged[0][1], staged
    assert staged[0][2] is True
    found = await ModuleStore(engine).operation_named(tenant, "transfer_funds")
    assert found is not None
    served = found[1]
    assert served["approval_mode"] == "reviewer", "calls already ask a reviewer: the ask is not waiting on the review"
    assert served["amount_max"] is not None and float(served["amount_max"]) == float(op["amountMax"]), (
        "the raised limit is still staged"
    )


@pytest.mark.parametrize("decision", ["approved", "returned"])
async def test_a_stricter_answer_applies_while_a_version_waits_and_survives_the_decision(
    asking: Api, engine: AsyncEngine, decision: str
) -> None:
    await _published_as(asking, "update_address", NONE)
    await _set(asking, "update_address", {"approverTeam": "team_retail"})
    opened = await asking.call("POST", f"{MOD}/versions", json={"note": "Another approving team"})
    assert opened.json()["data"]["versions"][0]["status"] == "in_review", opened.text[:300]
    path = f"{MOD}/operations/{(await _op(asking, 'update_address'))['id']}"

    stricter = await asking.call("PATCH", path, json=REVIEWER)
    assert stricter.status_code == 200, stricter.text
    assert any(v["status"] == "in_review" for v in stricter.json()["data"]["versions"]), "the review keeps waiting"
    assert (await _call(asking, "r0")).status_code == 403, "the next call already waits for an approval"
    first = "Only a stricter approval can be saved until a Security reviewer decides the version in review."
    for other in ({"description": "Wording"}, NONE):
        refused = await asking.call("PATCH", path, json=other)
        assert refused.status_code == 409, refused.text
        lines = refused.json()["error"]["message"].split("\n")
        assert lines[0] == first, lines
        assert lines[1].startswith("Not saved: "), lines
    # The refusal names the field it refused.
    wording = await asking.call("PATCH", path, json={"description": "Wording"})
    assert wording.json()["error"]["message"].split("\n")[1] == "Not saved: description.", wording.text

    assert (await asking.decide(MOD, decision, "Checked")).status_code == 200
    assert (await _op(asking, "update_address"))["approvalMode"] == "reviewer"
    assert (await _grantable(asking, engine))["update_address"]["answer"] == "reviewer"


async def test_only_a_person_who_may_edit_changes_the_answer_and_a_builder_cannot_loosen_it_live(
    tools: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    c, people = tools
    store = ModuleStore(engine)
    stored = await store.get(tenant, "mod_core_banking")
    assert stored is not None
    ops = [{**o, "approval_mode": None} if o["name"] == "update_address" else o for o in stored["operations"]]
    await store.put(
        {**stored, "operations": ops},  # pyright: ignore[reportArgumentType]
        expected_revision=stored["revision"],
    )
    url = "/v1/tool-modules/mod_core_banking"
    detail = (await c.get(url, headers=people["ana"])).json()["data"]
    op = next(o for o in detail["operations"] if o["name"] == "update_address")

    refused = await c.patch(f"{url}/operations/{op['id']}", json=REVIEWER, headers=people["ravi"])
    assert refused.status_code == 403, refused.text
    unchanged = (await c.get(url, headers=people["ana"])).json()["data"]
    assert next(o for o in unchanged["operations"] if o["name"] == "update_address")["approvalMode"] is None

    tight = await c.patch(f"{url}/operations/{op['id']}", json=REVIEWER, headers=people["james"])
    assert tight.status_code == 200, tight.text[:300]
    assert tight.json()["data"]["pendingChanges"] == [], "a builder's tightening applies at once"
    loose = await c.patch(f"{url}/operations/{op['id']}", json=NONE, headers=people["james"])
    assert [ch["major"] for ch in loose.json()["data"]["pendingChanges"]] == [True], "a builder's loosening is staged"


async def test_an_at_once_change_is_audited_and_the_next_call_waits(
    asking: Api, engine: AsyncEngine, tenant: str
) -> None:
    await _published_as(asking, "update_address", NONE)
    assert (await _call(asking, "a0")).status_code == 200, "published to run without asking"

    async def rows(name: str) -> list[dict[str, Any]]:
        async with engine.connect() as conn:
            q = sa.select(service_outbox).where(service_outbox.c.tenant_id == tenant, service_outbox.c.name == name)
            return [dict(r) for r in (await conn.execute(q)).mappings()]

    audit_before, told_before = len(await rows("audit.recorded")), len(await rows("policy.changed"))
    await _set(asking, "update_address", REVIEWER)
    entries = (await rows("audit.recorded"))[audit_before:]
    assert len(entries) == 1, entries
    [entry] = entries
    assert entry["actor"], "names who changed it"
    summary = str(entry["payload"]["detail"]["summary"])
    assert "update_address" in summary and "reviewer" in summary, summary
    assert len(await rows("policy.changed")) == told_before + 1, "agents are told to drop their kept tool list"
    waits = await _call(asking, "a1")
    assert waits.status_code == 403 and "needs an approval token" in waits.text, waits.text


async def _audit_entries(engine: AsyncEngine, tenant: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        q = sa.select(service_outbox).where(
            service_outbox.c.tenant_id == tenant, service_outbox.c.name == "audit.recorded"
        )
        return [dict(r) for r in (await conn.execute(q)).mappings()]


async def test_a_tightening_never_loosens_what_calls_run_while_a_looser_answer_waits(
    asking: Api, engine: AsyncEngine
) -> None:
    # Published: asks a reviewer. Staged: runs without asking. Then "ask the person", stricter than the staged answer
    # but looser than what calls run: calls keep the reviewer.
    await _set(asking, "update_address", NONE)
    await _set(asking, "update_address", {"approvalMode": "person"})
    assert (await _grantable(asking, engine))["update_address"]["answer"] == "reviewer"


async def test_a_second_approver_reaches_calls_while_another_change_waits(
    asking: Api, engine: AsyncEngine, tenant: str
) -> None:
    await _set(asking, "update_address", {"approverTeam": "team_retail"})  # staged: gives the module a baseline
    saved = await _set(asking, "update_address", {"approvers": 2})
    assert [c["field"] for c in _changes(saved, "update_address")] == ["approverTeam"], saved["pendingChanges"]
    policy = await asking.client.get("/v1/tools/update_address", headers=await _team_headers(engine, tenant))
    assert policy.json()["data"]["approval"]["approvers"] == 2, "calls need two approvers at once"


async def test_the_audit_entry_records_what_calls_ran_before_not_the_edited_row(
    asking: Api, engine: AsyncEngine, tenant: str
) -> None:
    await _published_as(asking, "update_address", {"approvalMode": "person"})
    await _set(asking, "update_address", FOLLOW_APP)  # staged: calls still ask the person
    before = len(await _audit_entries(engine, tenant))
    await _set(asking, "update_address", REVIEWER)
    [entry] = (await _audit_entries(engine, tenant))[before:]
    detail = entry["payload"]["detail"]
    assert entry["actor"], "names who changed it"
    assert detail["before"]["approvalMode"] == "person", detail
    assert detail["after"]["approvalMode"] == "reviewer", detail


async def test_a_tightening_that_undoes_a_staged_loosening_leaves_nothing_for_security(asking: Api) -> None:
    await _set(asking, "update_address", {"approvers": 2})
    staged = await _set(asking, "update_address", {"approvers": 1})
    assert [c["major"] for c in _changes(staged, "update_address") if c["field"] == "approvers"] == [True]
    back = await _set(asking, "update_address", {"approvers": 2})
    assert [c for c in back["pendingChanges"] if c["operation"] == "update_address"] == [], back["pendingChanges"]
    publish = await asking.call("POST", f"{MOD}/versions", json={"note": "Nothing to review"})
    assert publish.status_code == 400, publish.text
    detail = await _detail(asking)
    assert not any(v["status"] == "in_review" for v in detail["versions"]), detail["versions"]


async def _as_http(engine: AsyncEngine, tenant: str) -> None:
    """The seed's update_address made an HTTP operation, so its headers and timeout can be edited."""
    store = ModuleStore(engine)
    stored = await _stored(engine, tenant)
    ops = [{**o, "executor": "http"} if o["name"] == "update_address" else o for o in stored["operations"]]
    await store.put(
        {**stored, "operations": ops},  # pyright: ignore[reportArgumentType]
        expected_revision=stored["revision"],
    )


async def _served_shape(engine: AsyncEngine, tenant: str) -> tuple[Any, Any, Any]:
    """The headers, timeout and response transform a call to update_address runs with."""
    found = await ModuleStore(engine).operation_named(tenant, "update_address")
    assert found is not None
    served = found[1]
    return served.get("headers") or [], served.get("timeout_ms"), served.get("response_transform")


@pytest.mark.parametrize(
    ("steps", "returned"),
    [
        (
            [{"approvers": 2}, {"headers": [{"key": "X-Probe", "value": "1"}]}, {"approvers": 1}, {"approvers": 2}],
            False,
        ),
        ([{"timeoutMs": 4321}, NONE], True),
    ],
    ids=["approvers-undone", "returned-version-tightened"],
)
async def test_undoing_a_staged_loosening_releases_no_other_staged_edit_to_calls(
    asking: Api, engine: AsyncEngine, tenant: str, steps: list[dict[str, Any]], returned: bool
) -> None:
    """Fails when a tightening that brings the answer back to what calls run drops the published copy while a
    header or timeout edit still waits: that edit then reaches calls with no publish and no version, including the
    edits of a version Security returned."""
    await _as_http(engine, tenant)
    before = await _served_shape(engine, tenant)
    for body in steps:
        await _set(asking, "update_address", body)
    if returned:
        opened = await asking.call("POST", f"{MOD}/versions", json={"note": "Timeout and run unattended"})
        assert opened.json()["data"]["versions"][0]["status"] == "in_review", opened.text[:300]
        assert (await asking.decide(MOD, "returned", "Not this one")).status_code == 200
        await _set(asking, "update_address", REVIEWER)
    assert await _served_shape(engine, tenant) == before, "calls run only what was published"


# Each refused field as the not-saved sentence must name it: any one of these words will do.
_PLAIN = {
    "amountMax": ("amount limit",),
    "enabled": ("on/off", "switch", "turn"),
    "description": ("description",),
    "rateLimitPerMin": ("rate limit",),
}


@pytest.mark.parametrize(
    "extra",
    [{}, {"description": "Moves money between accounts", "rateLimitPerMin": 999}],
    ids=["two-refused", "four-refused"],
)
async def test_a_tightening_saved_with_a_loosening_during_a_review_still_applies(
    asking: Api, engine: AsyncEngine, tenant: str, extra: dict[str, Any]
) -> None:
    """Fails when one save that asks for a second approver, raises the amount limit and disables the tool (and, in the
    second case, also edits the description and the rate limit), sent while a version waits for Security, is refused
    whole, or saves the approver and answers as if it all saved: the second approver reaches calls at once, and the
    answer names every field it did not save, in plain words, in one sentence under 20 words that says who decides
    the review."""
    store = ModuleStore(engine)
    stored = await _stored(engine, tenant)
    ops = [{**o, "enabled": True} if o["name"] == "transfer_funds" else o for o in stored["operations"]]
    await store.put(
        {**stored, "operations": ops},  # pyright: ignore[reportArgumentType]
        expected_revision=stored["revision"],
    )
    await _published_as(asking, "transfer_funds", {"approvers": 1, "approvalMode": None})
    await _set(asking, "update_address", {"approverTeam": "team_retail"})
    opened = await asking.call("POST", f"{MOD}/versions", json={"note": "Another approving team"})
    assert opened.json()["data"]["versions"][0]["status"] == "in_review", opened.text[:300]
    op = await _op(asking, "transfer_funds")
    assert op["enabled"] is True, "the tool starts enabled, so a disable is a real change"
    raised = float(op["amountMax"]) + 1000

    mixed = await asking.call(
        "PATCH", f"{MOD}/operations/{op['id']}", json={"approvers": 2, "amountMax": raised, "enabled": False, **extra}
    )
    policy = await asking.client.get("/v1/tools/transfer_funds", headers=await _team_headers(engine, tenant))
    assert policy.json()["data"]["approval"]["approvers"] == 2, f"the tightening applies at once: {mixed.text[:300]}"
    after = await _op(asking, "transfer_funds")
    assert float(after["amountMax"]) == float(op["amountMax"]), "the raise is refused"
    assert after["enabled"] is True, "the disable is refused"
    assert any(v["status"] == "in_review" for v in (await _detail(asking))["versions"]), "the review keeps waiting"

    # The caller is told what was not saved: every refused field, and one sentence under 20 words that names
    # Security, with a curly apostrophe (the console shows it; a 409 would roll the tightening back).
    assert mixed.status_code == 200, mixed.text[:300]
    not_saved = mixed.json()["data"].get("notSaved")
    assert not_saved is not None, f"the answer names nothing it refused: {sorted(mixed.json()['data'])}"
    refused = sorted(["amountMax", "enabled", *extra])
    assert sorted(not_saved["fields"]) == refused, not_saved
    sentence = str(not_saved["message"])
    assert "\n" not in sentence and sentence.count(".") == 1 and sentence.endswith("."), sentence
    unnamed = [f for f in refused if not any(w in sentence.lower() for w in _PLAIN[f])]
    assert unnamed == [], f"the sentence does not name {unnamed}: {sentence}"
    assert len(sentence.split()) < 20, f"{len(sentence.split())} words: {sentence}"
    assert "Security" in sentence and chr(0x2019) in sentence, sentence


CODE: dict[str, Any] = {
    "source": "def main(args):\n    return {}\n",
    "entry": "main",
    "bindings": [],
    "secrets": [],
    "limits": {"memoryMb": 256, "timeS": 10, "calls": 20},
}


SECRET = [{"code": {"source": CODE["source"], "secrets": ["BANK_KEY"]}}]


@pytest.mark.parametrize(
    ("executor", "steps", "after_return", "waits"),
    [
        ("code", SECRET, [], True),
        ("code", SECRET, [{"description": "Reads the account before it writes"}], True),
        ("http", [{"timeoutMs": 4321}, NONE], [REVIEWER], False),
    ],
    ids=["added-secret", "added-secret-then-minor-edit", "timeout"],
)
async def test_a_returned_version_publishes_again_only_through_the_review_its_changes_need(
    asking: Api,
    engine: AsyncEngine,
    tenant: str,
    *,
    executor: str,
    steps: list[dict[str, Any]],
    after_return: list[dict[str, Any]],
    waits: bool,
) -> None:
    """Fails when a version Security returned, holding a major change outside the approval fields (a code tool that
    may now use a secret), is published again as a minor version with no review, whether or not a minor edit was
    saved after the return; or when a returned minor edit (a timeout) can never ship once the loosening beside it is
    undone."""
    store = ModuleStore(engine)
    stored = await _stored(engine, tenant)
    extra: dict[str, Any] = {"code": CODE} if executor == "code" else {}
    ops = [{**o, "executor": executor, **extra} if o["name"] == "update_address" else o for o in stored["operations"]]
    await store.put(
        {**stored, "operations": ops},  # pyright: ignore[reportArgumentType]
        expected_revision=stored["revision"],
    )
    for body in steps:
        await _set(asking, "update_address", body)
    opened = await asking.call("POST", f"{MOD}/versions", json={"note": "First try"})
    assert opened.json()["data"]["versions"][0]["status"] == "in_review", opened.text[:300]
    assert (await asking.decide(MOD, "returned", "Not this one")).status_code == 200
    for body in after_return:  # a minor edit, or the loosening undone with the timeout edit left
        await _set(asking, "update_address", body)

    again = await asking.call("POST", f"{MOD}/versions", json={"note": "Second try"})
    newest = again.json()["data"]["versions"][0] if again.status_code == 200 else None
    if waits:
        assert newest is None or newest["status"] == "in_review", (
            f"published {newest['version']} without review: {newest}"
        )
        if newest is not None:
            # The reviewer reads the version's change list: it names the secret the tool may now use.
            details = [str(c["detail"]) for c in newest["changes"]]
            assert any("BANK_KEY" in d for d in details), f"the review hides the added secret: {details}"
    else:
        assert newest is not None and newest["status"] == "published", again.text[:300]


@pytest.mark.parametrize(
    ("setup", "loosen", "live_field", "live"),
    [
        ([], NONE, "liveAnswer", "reviewer"),
        ([{"approvers": 2}], {"approvers": 1}, "liveApprovers", 2),
    ],
    ids=["answer", "approvers"],
)
async def test_a_staged_loosening_shows_what_calls_run_right_now(
    asking: Api, setup: list[dict[str, Any]], loosen: dict[str, Any], live_field: str, live: Any
) -> None:
    for body in setup:
        await _set(asking, "update_address", body)
    await _set(asking, "update_address", loosen)
    op = await _op(asking, "update_address")
    assert op.get(live_field) == live, op
    key = "answer" if live_field == "liveAnswer" else "approvers"
    assert op[key] == next(iter(loosen.values())), "the row keeps the staged value"
