"""What the contract gate refuses: a route the committed document does not hold, an untyped route off the allowlist, a
typed route still on it, a repeated, missing or badly named operationId, and a missing or unknown public marking. And
where it runs: the commit hook
skips service builds, so this check is what blocks the merge: `make verify` of a service runs `openapi-check`, which
CI's service job runs for every service the change touches."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ops_service_kit import openapi
from ops_service_kit.http import PUBLIC_MARK

ROOT = Path(__file__).resolve().parents[3]


def test_a_route_added_without_regenerating_the_document_is_refused(tmp_path: Path) -> None:
    app = FastAPI(title="probe")
    committed = tmp_path / "openapi.json"
    committed.write_text(openapi.render(app.openapi()))
    allow = tmp_path / "openapi-untyped.txt"
    allow.write_text("# 0 untyped operations\n")

    @app.get("/probe")
    async def probe() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {}

    app.openapi_schema = None
    code, lines = openapi.report(
        app.openapi(), allowlist_path=allow, document_path=committed, committed=None, write=False
    )
    assert code == 1 and any("differs from the app's document" in line for line in lines), lines
    _, after = openapi.report(app.openapi(), allowlist_path=allow, document_path=committed, committed=None, write=True)
    assert not any("differs from the app's document" in line for line in after), after


def prerequisites(makefile: str, target: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """The targets `target` runs, through the targets it names (verify -> checks -> openapi-check)."""
    found = re.search(rf"^{target}:([^#\n]*)", makefile, re.MULTILINE)
    names: set[str] = set(found.group(1).split()) if found else set()
    for name in sorted(names - seen):
        names |= prerequisites(makefile, name, seen | names)
    return names


def test_every_service_with_a_committed_document_runs_the_gate_in_its_verify() -> None:
    """A service with no committed document yet (runner-service) has nothing for the gate to compare."""
    gated = sorted(p.parent for p in ROOT.glob("services/*/openapi.json"))
    assert gated, "no service has a committed document"
    for service in gated:
        assert "openapi-check" in prerequisites((service / "Makefile").read_text(), "verify"), service.name


def _doc(*ops: tuple[str, str, str, str]) -> dict[str, Any]:
    """A document of (method, path, tag, operation id) rows, each typed and marked for the SDK."""
    paths: dict[str, dict[str, Any]] = {}
    for method, path, tag, oid in ops:
        paths.setdefault(path, {})[method] = {
            "operationId": oid,
            "tags": [tag],
            PUBLIC_MARK: "sdk",
            "responses": {
                "200": {"description": "ok", "content": {"application/json": {"schema": {"type": "string"}}}}
            },
        }
    return {"openapi": "3.1.0", "info": {"title": "probe", "version": "1"}, "paths": paths}


def test_a_name_that_breaks_the_naming_rules_is_refused_and_a_good_one_passes(tmp_path: Path) -> None:
    """sdk-v2 N1, N2, N3 and N5: the handler never repeats its tag, is at most three words, and a tag is one
    resource in lower case, a sub-resource written parent.child."""
    allow = tmp_path / "openapi-untyped.txt"
    allow.write_text("# 0 untyped operations\n")
    bad = _doc(
        ("get", "/v1/me", "me", "me_me"),
        ("get", "/v1/people/names", "people", "people_people_names"),
        ("get", "/v1/agents/{id}/evals/runs/{run}/cases", "agents.evals", "agents_evals_runs_cases_list_all"),
        ("get", "/v1/skills", "Agents", "agents_list_skills"),
    )
    found = openapi.problems(bad, allowlist_path=allow, document_path=tmp_path / "none.json", committed=None)
    named = [line for line in found if " N" in line]
    assert any(line.startswith("me_me: N2") for line in named), found
    assert any(line.startswith("people_people_names: N2") for line in named), found
    assert any(line.startswith("agents_evals_runs_cases_list_all: N5") for line in named), found
    assert any(line.startswith("agents_list_skills: N1") for line in named), found
    good = _doc(
        ("get", "/v1/me", "me", "me_get"),
        ("get", "/v1/people/names", "people", "people_names"),
        ("get", "/v1/agents/{id}/evals/runs", "agents.evals", "agents_evals_runs_list"),
    )
    found = openapi.problems(good, allowlist_path=allow, document_path=tmp_path / "none.json", committed=None)
    assert [line for line in found if " N" in line or "not named" in line] == [], found


def test_each_guarded_change_is_a_finding(tmp_path: Path) -> None:
    allow = tmp_path / "openapi-untyped.txt"
    allow.write_text("# 1 untyped operations\nagents_get\n")
    doc = _doc(
        ("get", "/v1/agents", "agents", "agents_list"),
        ("get", "/v1/agents/{id}", "agents", "agents_get"),
        ("get", "/v1/workflows", "agents", "agents_list"),
        ("get", "/v1/tools", "tools", "tools_list"),
        ("get", "/v1/runs", "runs", "list_runs_v1_runs_get"),
        ("get", "/v1/skills", "skills", "skills_list"),
        ("get", "/v1/teams", "teams", "teams_list"),
    )
    paths = doc["paths"]
    paths["/v1/agents"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] = {}
    del paths["/v1/tools"]["get"]["operationId"]
    del paths["/v1/skills"]["get"][PUBLIC_MARK]
    paths["/v1/teams"]["get"][PUBLIC_MARK] = "public"
    found = openapi.problems(doc, allowlist_path=allow, document_path=tmp_path / "none.json", committed=None)
    for finding in (
        "agents_list: success response has no schema",
        "GET /v1/workflows: operationId agents_list repeats",
        "GET /v1/tools: no operationId",
        "agents_get: on the allowlist but typed now",
        "list_runs_v1_runs_get: not named <tag>_<handler>",
        "skills_list: x-ops-public is None",
        "teams_list: x-ops-public is 'public'",
        "none.json differs",
    ):
        assert any(line.startswith(finding) for line in found), (finding, found)
