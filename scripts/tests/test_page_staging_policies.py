"""A page marked safe for staging may turn a policy on in the roles team (uc-988 and uc-989 turn on AI steps); the
staging target puts every policy the page changed back when the page ends, even when it fails, so the team is left as
the run found it."""

from __future__ import annotations

import io
import signal
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, ClassVar

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs/usecases/lib"))

import page_staging

TEAM = "team_roles"


class Reply:
    def __init__(self, data: Any, status: int = 200) -> None:
        self.status_code, self.data, self.text = status, data, str(data)

    def json(self) -> Any:
        return {"success": True, "data": self.data}


class Platform:
    """The policies routes of platform-service, as the acting team sees them. A per-team policy (aiSteps) is listed as
    the map of every team's value, and PUT takes one bool for the acting team, refusing anything else with 400
    policy_value, as ops_access.policies.check_value does."""

    PER_TEAM: ClassVar[set[str]] = {"aiSteps"}

    def __init__(self, values: dict[str, Any]) -> None:
        self.values = {k: dict(v) if isinstance(v, dict) else v for k, v in values.items()}
        self.headers = {"X-Team-Id": TEAM}

    def get(self, path: str, **_: Any) -> Reply:
        # A fresh copy each time, as a response body is: a held reply never changes when the policy does.
        return Reply([{"key": k, "value": dict(v) if isinstance(v, dict) else v} for k, v in self.values.items()])

    def put(self, path: str, json: Any, **_: Any) -> Reply:
        key = path.rsplit("/", 1)[1]
        if key in self.PER_TEAM:
            if not isinstance(json["value"], bool):
                return Reply({"code": "policy_value"}, 400)
            self.values[key][TEAM] = json["value"]
        else:
            self.values[key] = json["value"]
        return Reply({})


def test_a_policy_the_page_turned_on_is_put_back_after_the_page_fails() -> None:
    platform = Platform({"aiSteps": {"team_other": True}, "chatRetentionDays": 30})
    with pytest.raises(RuntimeError), page_staging.policies_kept(lambda: nullcontext(platform)):
        platform.put("/v1/policies/aiSteps", {"value": True})
        platform.put("/v1/policies/chatRetentionDays", {"value": 7})
        raise RuntimeError("a step failed")
    assert platform.values["chatRetentionDays"] == 30
    assert not platform.values["aiSteps"].get(TEAM), "the roles team keeps AI steps on"
    assert platform.values["aiSteps"]["team_other"] is True, "another team's setting is left alone"


def test_a_restore_the_route_refuses_fails_the_run() -> None:
    platform = Platform({"aiSteps": {}})
    platform.put = lambda path, json, **_: Reply({"code": "policy_value"}, 400)  # type: ignore[method-assign]
    with pytest.raises(SystemExit), page_staging.policies_kept(lambda: nullcontext(platform)):
        platform.values["aiSteps"] = {TEAM: True}


def test_a_policy_read_the_route_refuses_fails_the_run() -> None:
    platform = Platform({"aiSteps": {}})
    platform.get = lambda path, **_: Reply({"code": "permissions_changed"}, 401)  # type: ignore[method-assign]
    with pytest.raises(SystemExit), page_staging.policies_kept(lambda: nullcontext(platform)):
        pass


class Stale:
    """Platform-service's permission version: a policy write moves it, and a token issued before is refused with 401
    permissions_changed. The harness caches a role's staging sign-in, so a second client of the same role reuses the
    first token unless its cache entry is cleared."""

    def __init__(self) -> None:
        self.version = 1
        self.policies = Platform({"aiSteps": {}})

    def view(self, token: int) -> Any:
        outer = self

        class View:
            headers = outer.policies.headers

            def get(self, path: str, **kw: Any) -> Reply:
                return (
                    outer.policies.get(path, **kw)
                    if token == outer.version
                    else Reply({"code": "permissions_changed"}, 401)
                )

            def put(self, path: str, json: Any, **kw: Any) -> Reply:
                if token != outer.version:
                    return Reply({"code": "permissions_changed"}, 401)
                outer.version += 1
                return outer.policies.put(path, json, **kw)

        return View()


def test_the_restore_after_a_policy_write_signs_in_again(monkeypatch: pytest.MonkeyPatch) -> None:
    platform = Stale()
    cache: dict[Any, int] = {}

    def client(service: str, role: str) -> Any:
        token = cache.setdefault((1, role), platform.version)
        return nullcontext(platform.view(token))

    monkeypatch.setattr(page_staging.h, "client", client)
    monkeypatch.setattr(page_staging.h, "_STAGING_SESSIONS", cache)
    with page_staging.policies_kept(lambda: page_staging.fresh_client("builder")):
        with page_staging.fresh_client("builder") as page:
            assert page.put("/v1/policies/aiSteps", {"value": True}).status_code == 200
        assert page.get("/v1/policies").status_code == 401, "the page's own token is stale after its policy write"
    assert not platform.policies.values["aiSteps"].get(TEAM), "the roles team keeps AI steps on"


def test_the_page_profile_carries_the_refresh_token_so_a_stale_token_renews(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        page_staging.h, "_STAGING_SESSIONS", {(1, "builder"): {"token": "t1", "refreshToken": "r1", "team": TEAM}}
    )
    profile = page_staging.profile_of(
        "builder", {"Authorization": "Bearer t1", "X-Team-Id": TEAM}, {"platform": "https://x"}
    )
    assert profile["accessToken"] == "t1" and profile["refreshToken"] == "r1"


def test_a_listing_the_route_refuses_stops_the_run_instead_of_reading_empty() -> None:
    class Refused:
        def get(self, path: str, **_: Any) -> Reply:
            return Reply({"code": "permissions_changed"}, 401)

    with pytest.raises(SystemExit):
        page_staging._listing("uc12345678", Refused(), Refused())  # pyright: ignore[reportPrivateUsage]


def test_the_sweep_signs_in_again_before_it_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    """The restore's own PUT moves the permission version, so the sweep may not reuse the token the page ran on."""
    order: list[str] = []
    keys = type("Keys", (), {"key": "STG_ROLE_BUILDER_2"})
    accounts = type(
        "Accounts",
        (),
        {"read_env": staticmethod(lambda _p: {}), "roles_file": staticmethod(lambda: "x"), "TEAMS": {1: keys}},
    )
    monkeypatch.setattr(page_staging.h, "BASE_URL", "https://ops-stg.fly.dev")
    monkeypatch.setattr(page_staging.h, "OPS_ENV", "staging")
    monkeypatch.setenv(page_staging.h.STAGING_HOST_VAR, "ops-stg.fly.dev")
    monkeypatch.setattr(page_staging.h, "role_accounts", lambda: accounts)
    monkeypatch.setattr(page_staging.h, "sign_in_again", lambda role, team=1: order.append(f"sign in {role} {team}"))
    monkeypatch.setattr(page_staging, "_sweep_team", lambda prefix, n: order.append(f"sweep {n}"))
    page_staging.sweep("uc12345678")
    assert order == ["sign in builder 1", "sweep 1"]


def test_a_refused_restore_still_runs_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    swept: list[str] = []
    monkeypatch.setattr(page_staging, "sweep", swept.append)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    platform = Platform({"aiSteps": {}})
    reads = {"n": 0}
    listed = platform.get

    def get(path: str, **kw: Any) -> Reply:
        reads["n"] += 1
        if reads["n"] == 2:  # the read after the page: it turned AI steps on
            platform.values["aiSteps"][TEAM] = True
        return listed(path, **kw)

    platform.get = get  # type: ignore[method-assign]
    platform.put = lambda path, json, **_: Reply({"code": "policy_value"}, 400)  # type: ignore[method-assign]
    with pytest.raises(SystemExit):
        page_staging.keep_and_sweep("uc12345678", lambda: nullcontext(platform))
    assert swept == ["uc12345678"]


def test_sigterm_ends_the_run_through_its_finally() -> None:
    before = signal.getsignal(signal.SIGTERM)
    try:
        page_staging.exit_on_sigterm()
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        with pytest.raises(SystemExit):
            handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, before)


def test_an_object_policy_the_page_changed_is_put_back_as_the_team_had_it() -> None:
    asking = {"ask": True, "answer": "person"}
    platform = Platform({"appChanges": {TEAM: {"ask": False, "answer": "person"}}, "appChangesByApp": {}})

    def put(path: str, json: Any, **kw: Any) -> Reply:
        key = path.rsplit("/", 1)[1]
        platform.values[key][TEAM] = json["value"]
        return Reply({})

    platform.put = put  # type: ignore[method-assign]
    with page_staging.policies_kept(lambda: nullcontext(platform)):
        platform.put("/v1/policies/appChanges", {"value": asking})
        platform.put("/v1/policies/appChangesByApp", {"value": {"salesforce": {"answer": "person"}}})
    assert platform.values["appChanges"][TEAM] == {"ask": False, "answer": "person"}
    assert platform.values["appChangesByApp"][TEAM] == {}


def test_a_spend_count_the_route_refuses_does_not_stop_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model-spend count reads a workflow's runs, which a draft that never went live answers 404; the run's
    workflows and files are deleted all the same."""
    prefix = "uc12345678"
    deleted: list[str] = []

    class Agents:
        def get(self, path: str, **_: Any) -> Reply:
            if path == "/v1/workflows/definitions":
                return Reply([{"workflowId": f"{prefix}_sort"}])
            if path.endswith("/runs"):
                return Reply({"code": "not_found"}, 404)
            if path in ("/v1/agents", "/v1/skills"):
                return Reply([])
            return Reply({"definition": {"nodes": [{"type": "ops.ai.classify"}]}})

        def delete(self, path: str, **_: Any) -> Reply:
            deleted.append(path)
            return Reply({}, 204)

    class Files:
        def get(self, path: str, **_: Any) -> Reply:
            return Reply([])

    monkeypatch.setattr(
        page_staging.h, "client", lambda svc, *a, **k: nullcontext(Agents() if svc == "agents" else Files())
    )
    page_staging._sweep_team(prefix, 1)  # pyright: ignore[reportPrivateUsage]
    assert deleted == [f"/v1/workflows/definitions/{prefix}_sort"]


class Team:
    """The four lists the sweep reads, newest first and one page at a time, with the search every list takes. An agent a
    workflow runs is refused with 409 while that workflow is there."""

    def __init__(self, **rows: list[dict[str, Any]]) -> None:
        self.rows = {
            "/v1/workflows/definitions": rows.get("workflows", []),
            "/v1/agents": rows.get("agents", []),
            "/v1/skills": rows.get("skills", []),
            "/v1/files": rows.get("files", []),
        }

    def get(self, path: str, params: dict[str, Any] | None = None, **_: Any) -> Reply:
        if path not in self.rows:
            return Reply({"definition": {"nodes": []}})
        asked = params or {}
        found = [r for r in self.rows[path] if asked.get("search", "") in f"{r.get('workflowId')} {r['name']}"]
        return Reply({"data": found[: asked.get("pageSize", 25)], "total": len(found)})

    def delete(self, path: str, **_: Any) -> Reply:
        listed, key = path.rsplit("/", 1)
        used = {r.get("runs") for r in self.rows["/v1/workflows/definitions"]}
        if listed == "/v1/agents" and key in used:
            return Reply({"code": "in_use"}, 409)
        self.rows[listed] = [r for r in self.rows[listed] if key not in (r.get("id"), r.get("workflowId"))]
        return Reply({}, 204)

    def left(self) -> list[str]:
        return [str(r["name"]) for rows in self.rows.values() for r in rows]


def _swept(monkeypatch: pytest.MonkeyPatch, prefix: str, team: Team) -> list[bool]:
    checked: list[bool] = []
    monkeypatch.setattr(page_staging.h, "client", lambda *_a, **_k: nullcontext(team))
    monkeypatch.setattr(page_staging.h, "check", lambda _name, ok, *_: checked.append(ok))
    page_staging._sweep_team(prefix, 1)  # pyright: ignore[reportPrivateUsage]
    return checked


def test_the_sweep_deletes_a_run_s_agents_and_skills_after_the_workflow_that_runs_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = "uc12345678"
    team = Team(
        workflows=[{"workflowId": f"{prefix}_payee", "name": f"{prefix} New payee check", "runs": "ag_1"}],
        agents=[{"id": "ag_1", "name": f"{prefix} Payee checker"}, {"id": "ag_2", "name": "Payee checker"}],
        skills=[{"id": "sk_1", "name": f"{prefix} Card dispute"}, {"id": "sk_2", "name": f"Copy of {prefix}"}],
    )
    assert _swept(monkeypatch, prefix, team) == [True]
    assert team.left() == ["Payee checker", f"Copy of {prefix}"], "only the run's own rows go"


def test_the_sweep_finds_a_run_s_row_behind_a_full_page_of_others(monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = "uc12345678"
    others = [{"id": f"sk_{n}", "name": f"Skill {n}"} for n in range(200)]
    team = Team(skills=[*others, {"id": "sk_mine", "name": f"{prefix} Card dispute"}])
    assert _swept(monkeypatch, prefix, team) == [True]
    assert f"{prefix} Card dispute" not in team.left()
