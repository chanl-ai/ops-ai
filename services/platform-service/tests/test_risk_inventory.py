"""The AI inventory (GET /v1/risk/inventory, its entries and its provider picker) over saved risk projects, by failure
mode: an added system losing its provider, model or version, or a project saved without them failing to list; an
agent project not reading as built here; another team reaching an entry; a filter, search or the Not assessed view
listing the wrong rows or counts; a repeat create with another provider answering the first project as if the same;
the provider picker listing a provider twice or another team's. Knowledge and agents are faked at the HTTP edge; the
platform app, its store and its database are real."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, SignInRig
from .test_risk_projects import PROJECTS, Edge, FakeAgents, FakeKnowledge

INVENTORY = "/v1/risk/inventory"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Set before `signin` builds the app, which reads its settings once.
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    kb, agents = FakeKnowledge(), FakeAgents()

    def client(audience: str, handler: Callable[[httpx.Request], Any]) -> ServiceClient:
        http = httpx.AsyncClient(base_url=f"http://{audience}", transport=httpx.MockTransport(handler))
        return ServiceClient(http, dev_service_signer(), "platform", audience)

    signin.app.state.risk_calls = PersonCalls.build(Settings(), kb=client("kb", kb), agents=client("agents", agents))
    return Edge(kb, agents)


def _body(name: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "kind": "vendor_feature", "usesAi": True, "residual": "medium", **more}


async def _own_team(signin: SignInRig, email: str, role: str) -> dict[str, str]:
    await signin.person(email, role=role)
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


async def _add(signin: SignInRig, name: str, **more: Any) -> dict[str, Any]:
    r = await signin.public.post(PROJECTS, json=_body(name, **more), headers=signin.admin)
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def test_an_added_system_lists_with_its_provider_model_and_version_and_an_agent_project_as_built_here(
    edge: Edge, signin: SignInRig
) -> None:
    edge.agents.agents["agt_claims"] = ("Claims triage assistant", signin.security_team)
    added = await _add(
        signin, "Telematics pricing model", kind="model", provider="Orbit Telematics", model="scoring-api", version="v5"
    )
    assert (added["provider"], added["model"], added["version"]) == ("Orbit Telematics", "scoring-api", "v5"), added
    # Saved without the inventory's fields, as every project before them was: they list empty.
    bare = await _add(signin, "Payroll vendor")
    built = await _add(
        signin, "Claims triage", kind="agent", subject={"kind": "agent", "id": "agt_claims"}, residual="high"
    )
    r = await signin.public.get(INVENTORY, params={"sortBy": "name", "sortOrder": "asc"}, headers=signin.admin)
    assert r.status_code == 200, r.text
    rows = {e["id"]: e for e in r.json()["data"]["data"]}
    assert [e["name"] for e in r.json()["data"]["data"]] == [
        "Claims triage",
        "Payroll vendor",
        "Telematics pricing model",
    ]
    seen = {k: rows[added["id"]][k] for k in ("kind", "provider", "model", "version", "source", "riskLevel")}
    assert seen == {
        "kind": "model",
        "provider": "Orbit Telematics",
        "model": "scoring-api",
        "version": "v5",
        "source": "added",
        "riskLevel": "medium",
    }, rows[added["id"]]
    assert [rows[bare["id"]][k] for k in ("provider", "model", "version")] == [None, None, None], rows[bare["id"]]
    assert (rows[built["id"]]["source"], rows[built["id"]]["riskLevel"]) == ("built_here", "high"), rows[built["id"]]
    # The owner by name, with the id a create takes.
    owner = rows[added["id"]]["owner"]
    assert owner and not owner.startswith("usr_") and rows[added["id"]]["ownerUserId"].startswith("usr_"), owner
    one = await signin.public.get(f"{INVENTORY}/{added['id']}", headers=signin.admin)
    assert (one.status_code, one.json()["data"]) == (200, rows[added["id"]]), one.text
    other = await _own_team(signin, f"inventory-other@{signin.zone}", "admin")
    hidden = await signin.public.get(f"{INVENTORY}/{added['id']}", headers=other)
    assert hidden.status_code == 404, hidden.text
    assert (await signin.public.get(INVENTORY, headers=other)).json()["data"]["data"] == []


async def test_the_inventory_filters_searches_and_counts_the_not_assessed_view(edge: Edge, signin: SignInRig) -> None:
    await _add(signin, "Fraud score model", kind="model", provider="Northwind Scoring", residual="high")
    await _add(signin, "Telematics pricing model", kind="model", provider="Orbit Telematics", residual="low")
    unrated = _body("Renewal reminder", kind="vendor_feature", provider="Orbit Telematics")
    del unrated["residual"]
    assert (await signin.public.post(PROJECTS, json=unrated, headers=signin.admin)).status_code == 201
    by_provider = await signin.public.get(INVENTORY, params={"provider": "Orbit Telematics"}, headers=signin.admin)
    page = by_provider.json()["data"]
    assert sorted(e["name"] for e in page["data"]) == ["Renewal reminder", "Telematics pricing model"], page
    # A facet leaves its own filter out, so both providers keep their counts while one is picked.
    assert page["facets"]["provider"] == {"Northwind Scoring": 1, "Orbit Telematics": 2}, page["facets"]
    assert page["facets"]["riskLevel"] == {"low": 1, "not_rated": 1}, page["facets"]
    not_assessed = (await signin.public.get(INVENTORY, params={"riskLevel": "not_rated"}, headers=signin.admin)).json()[
        "data"
    ]
    assert [(e["name"], e["riskLevel"]) for e in not_assessed["data"]] == [("Renewal reminder", None)], not_assessed
    assert not_assessed["facets"]["riskLevel"] == {"high": 1, "low": 1, "not_rated": 1}, not_assessed["facets"]
    # The page's filters pick several values; each is sent once and any of them matches.
    either = await signin.public.get(
        INVENTORY, params=[("riskLevel", "high"), ("riskLevel", "not_rated")], headers=signin.admin
    )
    assert sorted(e["name"] for e in either.json()["data"]["data"]) == ["Fraud score model", "Renewal reminder"], (
        either.text
    )
    searched = (await signin.public.get(INVENTORY, params={"search": "fraud"}, headers=signin.admin)).json()["data"]
    assert [e["name"] for e in searched["data"]] == ["Fraud score model"], searched
    assert searched["pagination"]["total"] == 1, searched["pagination"]


async def test_a_repeat_create_with_another_provider_is_refused_as_already_created(
    edge: Edge, signin: SignInRig
) -> None:
    body = _body("Fraud score model", id="rp_fraud_score", kind="model", provider="Northwind Scoring", version="v12")
    first = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    again = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert (first.status_code, again.status_code) == (201, 200), (first.text, again.text)
    changed = await signin.public.post(PROJECTS, json={**body, "version": "v13"}, headers=signin.admin)
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "already_created"), changed.text
    too_long = await signin.public.post(PROJECTS, json=_body("Long", provider="x" * 81), headers=signin.admin)
    assert (too_long.status_code, too_long.json()["error"]["code"]) == (400, "validation_failed"), too_long.text
    assert "provider" in too_long.text, too_long.text


async def test_the_provider_picker_lists_each_of_the_teams_providers_once_searched(
    edge: Edge, signin: SignInRig
) -> None:
    await _add(signin, "Telematics pricing model", provider="Orbit Telematics")
    await _add(signin, "Renewal reminder", provider="Orbit Telematics")
    await _add(signin, "Fraud score model", provider="Northwind Scoring")
    await _add(signin, "Payroll vendor")
    options = (await signin.public.get("/v1/risk/provider-options", headers=signin.admin)).json()["data"]
    assert [o["id"] for o in options["data"]] == ["Northwind Scoring", "Orbit Telematics"], options
    searched = await signin.public.get("/v1/risk/provider-options", params={"search": "orb"}, headers=signin.admin)
    assert [o["label"] for o in searched.json()["data"]["data"]] == ["Orbit Telematics"], searched.text
    other = await _own_team(signin, f"providers-other@{signin.zone}", "admin")
    theirs = await signin.public.get("/v1/risk/provider-options", headers=other)
    assert theirs.json()["data"]["data"] == [], theirs.text
