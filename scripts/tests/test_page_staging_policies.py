"""A page marked safe for staging may turn a policy on in the roles team (uc-988 and uc-989 turn on AI steps); the
staging target puts every policy the page changed back when the page ends, even when it fails, so the team is left as
the run found it."""

from __future__ import annotations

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
