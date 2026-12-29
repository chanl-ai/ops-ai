"""A tool that only loads knowledge, held by an agent, a skill or a workflow, by failure mode: what holds one is refused
when it is saved or published, its run is handed the tool, and an agent that does not hold one can be given it; a
workflow is published with a step whose call the team would be refused; a reference added to an agent takes the tool it
holds away; a template that needs its app's own loading tool cannot be installed or updated; and a slow or failing
tools-service holds a publish for a minute, or one that does not say whether calls are refused stops it."""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

import httpx
import pytest

from ops_agents.activities import tool_directory
from ops_agents.activities.tool_directory import (
    CatalogTools,
    LoadingTool,
    OperationRef,
    ToolDirectory,
    ToolsOperations,
    ToolsUnavailable,
    grants_for,
)
from ops_agents.store.tenancy import current_tenant
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.settings import Settings
from tests.conftest import scripted_model

from ..conftest import SEED, FakeGraphModels, empty_engine, started
from ..saves import save_agent, save_skill_draft
from .role_app import ok, role_app
from .test_engine_working_copy import WF, _publish, _published, _save, basic  # pyright: ignore[reportPrivateUsage]
from .test_template_install import AGENT, SOURCE, TOOLS, wire
from .test_template_update import OPS, SKILL, store

LOADS = "lookup_account"
FRAUD = "ag_fraud"
# A tool the agent does not hold, given to it by a reference.
GIVEN = "get_customer"


class Offered(ToolsOperations):
    """The fixture catalogue, less `LOADS` once `hidden`; a question about one tool goes to tools-service's route,
    which knows `LOADS` as a tool that only loads knowledge and no other name."""

    def __init__(self, inner: ToolDirectory) -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer), base_url="http://tools")
        super().__init__(ServiceClient(client, dev_service_signer(), "agents", "tools", tenant=current_tenant))
        self.inner, self.hidden = inner, False
        # Why tools-service refuses the team's calls of `LOADS`, None while they run.
        self.unavailable: dict[str, str] | None = None

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != f"/v1/tools/{LOADS}":
            return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "No tool"}})
        data = {"access": "read", "loadsKnowledge": True, "unavailable": self.unavailable}
        return httpx.Response(200, json={"success": True, "data": data})

    async def operations(self) -> list[OperationRef]:
        return [o for o in await self.inner.operations() if not (self.hidden and o.name == LOADS)]

    async def off_operations(self) -> list[OperationRef]:
        return []


def _data(r: httpx.Response, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def test_what_already_holds_a_loading_tool_still_saves_and_publishes_and_no_run_is_handed_it(
    graph_models: FakeGraphModels, database_url: str
) -> None:
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine, started(engine, settings, graph_models) as (app, c):
        rt = app.state.runtime
        rt.tool_directory = tools = Offered(CatalogTools(rt.catalog))
        skill: dict[str, Any] = {
            "name": "Read the account",
            "useWhen": "A person asks about an account.",
            "instructions": "Read the account.",
            "toolIds": [LOADS],
        }
        sid = _data(await c.post("/v1/skills", json={**skill, "source": f"Read it with @tool:{LOADS}."}), 201)["id"]
        steps = {"steps": [{"do": "Read the account.", "use": {"kind": "tool", "id": LOADS}}]}
        stepped = _data(await c.post("/v1/skills", json={**skill, "name": "Read in steps", **steps}), 201)["id"]
        view = await _published(c)
        flow = basic()
        next(n for n in flow["nodes"] if n["id"] == "lookup")["parameters"]["operation"] = LOADS

        tools.hidden = True

        assert LOADS in _data(await save_agent(c, FRAUD, {"role": "Watches wires"}))["toolIds"]
        version = _data(await c.get(f"/v1/agents/{FRAUD}"))["version"]
        _data(await c.post(f"/v1/agents/{FRAUD}/publish-requests", json={"version": version, "note": "go"}), 201)
        held = _data(await c.get(f"/v1/agents/{FRAUD}"))["toolIds"]
        assert [g.name for g in await grants_for(tools, held)] == [t for t in held if t != LOADS]

        for skill_id in (sid, stepped):
            _data(await save_skill_draft(c, skill_id, {"useWhen": "A person asks what an account holds."}))
            _data(await c.post(f"/v1/skills/{skill_id}/publish-requests", json={"note": ""}), 201)
            _data(await c.put(f"/v1/agents/{FRAUD}/skills/{skill_id}", json={"version": 1}))
        version = _data(await c.get(f"/v1/agents/{FRAUD}"))["version"]
        _data(await c.post(f"/v1/agents/{FRAUD}/publish-requests", json={"version": version, "note": "go"}), 201)

        base = _data(await _save(c, flow, view["saveBase"]))["saveBase"]
        why = "Accounts is off for this team."
        tools.unavailable = {"code": "APP_OFF_FOR_TEAM", "message": why}
        (blocked,) = _data(await c.get(f"{WF}/publish-preview"))["blockers"]
        assert (blocked["code"], blocked["node"]) == ("tool_not_available", "lookup") and why in blocked["message"]
        refused = await _publish(c, base)
        assert refused.status_code == 422 and why in refused.text, refused.text
        tools.unavailable = None
        assert _data(await c.get(f"{WF}/publish-preview"))["blockers"] == []
        _data(await _publish(c, base), 201)

        added = _data(await c.post(f"/v1/agents/{FRAUD}/references", json={"kind": "tool", "id": GIVEN}))["added"]
        assert [a["id"] for a in added] == [GIVEN]
        assert {LOADS, GIVEN} <= set(_data(await c.get(f"/v1/agents/{FRAUD}"))["toolIds"])

        given = await save_agent(c, "ag_branch", {"toolIds": ["lookup_customer", LOADS]})
        assert (given.status_code, given.json()["error"]["code"]) == (422, "spec_invalid"), given.text


async def test_a_question_tools_service_does_not_answer_is_refused_soon_and_an_older_answer_reads_as_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tool_directory, "LOADING_ANSWER_S", 0.5)
    answers: dict[str, Any] = {}

    async def answer(request: httpx.Request) -> httpx.Response:
        found = answers[request.url.path.rsplit("/", 1)[-1]]
        await asyncio.sleep(5 if found is None else 0.2)
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json={"data": found})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://tools")
    tools = ToolsOperations(ServiceClient(client, dev_service_signer(), "agents", "tools", tenant=lambda: "t_1"))
    # A tools-service from before it said whether calls are refused: the step is published, as it was then.
    answers |= {"web_get_page": {"access": "read", "loadsKnowledge": True}, "gone": httpx.Response(404, json={})}
    assert await tools.loading(["web_get_page", "gone"]) == {"web_get_page": LoadingTool("read", None)}
    # Asked together: one after another, three answers of 0.2 s would not fit in the 0.5 s.
    answers |= {n: {"access": "read", "loadsKnowledge": True} for n in ("a", "b", "c")}
    assert set(await tools.loading(["a", "b", "c"])) == {"a", "b", "c"}
    for silent in (None, httpx.Response(500, json={})):
        answers |= {"a": silent, "b": silent, "c": silent}
        started_at = time.monotonic()
        with pytest.raises(ToolsUnavailable):
            await tools.loading(["a", "b", "c"])
        assert time.monotonic() - started_at < 1


@pytest.mark.parametrize("kind", ["agent", "skill"])
async def test_a_template_that_needs_its_apps_loading_tool_is_installed_and_updated(kind: str) -> None:
    async with role_app(scripted_model()) as c:
        rt = store(c)
        listed: dict[str, Any] = {**{"agent": cast(dict[str, Any], AGENT), "skill": SKILL}[kind]}
        listed |= {"requires": {"tools": [LOADS, TOOLS[0]], "bind": []}}

        def shipped(template: dict[str, Any]) -> None:
            wire(c, [template])
            rt.tool_directory = Offered(rt.tool_directory)

        shipped(listed)
        r = await c.post(f"/v1/resources/{SOURCE}:{listed['id']}/copies", json={}, headers=OPS)
        made = ok(r, 201)["copy"]["recordId"]

        async def held() -> list[str]:
            if kind == "agent":
                return ok(await c.get(f"/v1/agents/{made}", headers=OPS))["toolIds"]
            return [t["toolId"] for t in ok(await c.get(f"/v1/skills/{made}", headers=OPS))["content"]["tools"]]

        assert await held() == [LOADS, TOOLS[0]]
        later = {"version": listed["version"] + 1, "digest": "9" * 64}
        shipped(listed | later | {"requires": {"tools": [LOADS, *TOOLS], "bind": []}})
        url = f"/v1/resources/{SOURCE}:{listed['id']}/copies/{made}/update"
        review = ok(await c.get(url, headers=OPS))
        ok(await c.post(url, json={"expect": review["expect"]}, headers=OPS))
        assert await held() == [LOADS, *TOOLS]
