"""The call log's rows, by failure mode: an approved write that does not say who approved it, a chat call whose run
cannot be told from a workflow's, and a refused call whose message holds more than our own words."""

from __future__ import annotations

from typing import Any, cast

import httpx

from ops_tools.modules.executions import call_row
from ops_tools.modules.seed import tool_title
from ops_tools.store.calls import GatewayCall
from ops_tools.store.modules import ModuleColumns

from .test_app_off_for_team import run_in
from .test_plugin_manifest_fields import (  # noqa: F401 - the fixture
    ID,
    TEAM,
    TokenDesk,
    admin,
    desk_rig,  # pyright: ignore[reportUnusedImport]
    turn_on,
)

BLANK = dict.fromkeys(GatewayCall.model_fields)


def _row(**over: Any) -> GatewayCall:
    return GatewayCall.model_validate({
        **BLANK,
        "id": "gwc_1", "created_at": "2026-10-17T10:00:00Z", "tool": "place_hold", "access": "write",
        "outcome": "ok", "latency_ms": 12, "sub": "user:j.richardson@harborpine.example", "act": "agent:ag_branch",
        "thread_id": "th_abc", "step": "s1", "approvers": [], "approval_token_id": None, "decision": "allow",
        "reasons": [], "effect": True, "input_hash": "h", "idempotency_key": "k", "effect_scope": "none", **over,
    })  # fmt: skip


def test_an_approved_write_names_who_approved_it() -> None:
    row = call_row(_row(approvers=["Maya Okafor"], approval_token_id="tok_1"), {}, None)
    assert row["approval"] == {"kind": "person", "tokenId": "tok_1", "by": "Maya Okafor"}


def test_a_chat_call_carries_its_thread_and_no_workflow() -> None:
    row = call_row(_row(access="read", tool="get_account"), {}, None)
    assert (row["runId"], row["workflowId"], row["agentSlug"]) == ("th_abc", "", "ag_branch")
    assert row["approval"] == {"kind": "none"}


def test_a_call_shows_its_tools_title_and_app_never_only_the_slug() -> None:
    """A chat, an approval and the call log read the tool's title and its app's name from the row."""
    module = cast(ModuleColumns, {"id": "mod_plugin_salesforce", "display_name": "Salesforce", "system": "Salesforce"})
    row = call_row(_row(tool="salesforce_get_record"), {}, module, "Get a record")
    assert (row["title"], row["app"]) == ("Get a record", "Salesforce"), row
    plain = call_row(_row(), {}, None)
    assert (plain["title"], plain["app"]) == ("Place hold", ""), "a tool with no title reads as words, not its slug"


def test_a_teams_own_tool_has_a_title_in_words() -> None:
    """A custom tool (`open_case`) was listed by its code name where every other tool shows a title."""
    cases = cast(ModuleColumns, {"name": "cases"})
    assert tool_title(cases, "open_case", None) == "Open case"
    assert tool_title(cases, "openCase", lambda m, op: None) == "Open case"
    assert tool_title(cases, "open_case", lambda m, op: "Open a case") == "Open a case"


def test_a_refused_call_carries_why_as_a_failed_one_does() -> None:
    """The call log words a call by its code and message; a refused one came without them, so it said only "Denied"."""
    how = "Website's Read a page is not added to this team; add it with `opsai apps add-tool plugin:web web_get_page`."
    why = {"code": "TOOL_NOT_ADDED", "message": how}
    for outcome in ("refused", "error"):
        row = call_row(_row(outcome=outcome, decision="deny", error=why), {}, None)
        assert (row.get("errorCode"), row.get("errorMessage")) == ("TOOL_NOT_ADDED", how), (outcome, row)
    ran = call_row(_row(), {}, None)
    assert "errorCode" not in ran and "errorMessage" not in ran, ran


def test_a_team_login_call_records_the_login_and_the_person_who_asked() -> None:
    """A chat on an app everyone uses with the team's login acts as that login; the audit row keeps who asked too."""
    team = _row(acting_for="j.richardson@harborpine.example", credential="team", signed_in_as="ops@harborpine.example")
    assert call_row(team, {}, None).get("runAs") == {
        "kind": "team",
        "login": "ops@harborpine.example",
        "askedBy": "j.richardson@harborpine.example",
    }
    # A team API key logs no credential, as it is not a sign-in; its login still makes it the team's.
    key = _row(acting_for="j.richardson@harborpine.example", credential=None, signed_in_as="Header key desk")
    assert call_row(key, {}, None).get("runAs") == {
        "kind": "team",
        "login": "Header key desk",
        "askedBy": "j.richardson@harborpine.example",
    }
    own = _row(acting_for="j.richardson@harborpine.example", credential="person")
    assert call_row(own, {}, None).get("runAs") == {"kind": "person", "email": "j.richardson@harborpine.example"}


async def test_a_refused_calls_message_is_our_own_words(
    desk_rig: tuple[Any, TokenDesk],  # noqa: F811
    tenant: str,
) -> None:
    """A refusal names the app, the tool and the setting to change, and holds no address, no header's value, no secret
    and no answer of the app. The amount a call asked for and the tool's own limit are the one exception: without them
    nobody could say why a transfer was refused."""
    (c, _, _, _), desk = desk_rig
    address, version, secret, answer = "api.multi.test", "2031-07", "zoom-at-1", "rec-1042"

    async def use(**settings: str) -> None:
        on = await turn_on(c, tenant, ID, credentials={"token": secret}, settings=settings)
        assert on.status_code == 200, on.text

    async def call(tool: str, **given: Any) -> httpx.Response:
        body = {"tool": tool, "input": given, "key": f"k-{tool}-{len(rows)}", "runContext": {"act": "test"}}
        return await c.post("/v1/calls", json=body, headers=run_in(tenant, TEAM))

    async def refused(tool: str, **given: Any) -> str:
        out = await call(tool, **given)
        assert out.status_code == 403, out.text
        read = await c.get(f"/v1/executions/{out.json()['error']['details']['callId']}", headers=admin(tenant))
        assert read.status_code == 200, read.text
        rows.append(read.json()["data"])
        return str(rows[-1]["errorMessage"])

    rows: list[dict[str, Any]] = []
    await use(api_version=version)
    ran = await call("fields_search")
    # All four are in play: the app was reached at the address with the header and the secret, and its answer came back.
    assert ran.status_code == 200 and answer in ran.text, ran.text
    sent = desk.seen[-1]
    assert (sent.url.host, sent.headers["X-Api-Version"]) == (address, version)
    assert sent.headers["Authorization"] == f"Bearer {secret}"

    over = await refused("fields_transfer", amount=7345.5, to="acct-7")
    assert "7345.5" in over and "5000" in over, over
    await use(api_version=version + "{{")
    assert "api_version" in await refused("fields_search")
    await use(api_version=version)
    removed = await c.delete(f"/v1/apps/plugin:{ID}/tools/fields_search", headers=admin(tenant))
    assert removed.status_code == 200, removed.text
    assert "Search records" in await refused("fields_search")
    off = await c.put(f"/v1/apps/plugin:{ID}/team", json={"enabled": False}, headers=admin(tenant))
    assert off.status_code == 200, off.text
    assert "off for this team" in await refused("fields_find", status="open")
    for row in rows:
        assert not [value for value in (address, version, secret, answer) if value in str(row)], row
