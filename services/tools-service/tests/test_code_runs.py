"""Code runs' calls back: the call token is this service's own and holds only for its purpose and its time, and
a secret handle becomes a value only for a bound secret handed to a read over http as a query value."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest

from ops_policy import HmacSigner, mint
from ops_service_kit.errors import Unauthorized, Unprocessable
from ops_tools.code_runs import CodeExecutor, RunClaims, code_signer, resolve_handles, run_claims
from ops_tools.modules.seed import load
from ops_tools.registry import Resolved
from ops_tools.store.modules import ModuleStore
from ops_tools.tools import ToolCaller

from .conftest import build_app

SIGNER = code_signer("test-secrets-key")
CALLER = ToolCaller(tenant_id="t1", team_id="team_a", sub="ana@example.test", kind="person")
CODE: dict[str, Any] = {
    "source": "def main(i):\n    return i",
    "bindings": ["get_account"],
    "secrets": ["BANK_KEY"],
    "limits": {},
}


def claims() -> RunClaims:
    token = CodeExecutor(None, SIGNER).token(
        cast(Any, {"name": "check_limit", "access": "read"}), CODE, CALLER, "k1", "test", module_team="team_a"
    )
    return run_claims(token, SIGNER)


class Secrets:
    async def lookup(self, _tenant: str, _team: str | None, names: list[str], **_: Any) -> dict[str, str]:
        return {n: f"value-of-{n}" for n in names}


def read(path: str = "/accounts", method: str = "GET", access: str = "read", executor: str = "http") -> Resolved:
    return Resolved(
        access, executor, None, cast(Any, {"name": "get_account", "path": path, "method": method, "body": None})
    )


def test_the_token_names_the_caller_and_what_the_function_may_use() -> None:
    c = claims()
    assert (c["tenant_id"], c["team_id"], c["sub"]) == ("t1", "team_a", "ana@example.test")
    assert c["bindings"] == ["get_account"] and c["secrets"] == ["BANK_KEY"]


def test_a_token_from_another_key_or_purpose_is_refused() -> None:
    forged = CodeExecutor(None, code_signer("another-key")).token(
        cast(Any, {"name": "x", "access": "read"}), CODE, CALLER, "k", None, module_team="team_a"
    )
    with pytest.raises(Unauthorized):
        run_claims(forged, SIGNER)
    approval_like = mint({"purpose": "approval", "tenant_id": "t1"}, SIGNER, ttl_s=60)
    with pytest.raises(Unauthorized):
        run_claims(approval_like, SIGNER)
    with pytest.raises(Unauthorized):
        run_claims(None, SIGNER)


def test_an_expired_token_is_refused() -> None:
    old = mint({"purpose": "code-run"}, HmacSigner.derived("test-secrets-key", "code-run"), ttl_s=1, now=1000)
    with pytest.raises(Unauthorized):
        run_claims(old, SIGNER)


async def test_a_bound_secret_becomes_a_query_value_and_is_named_for_scrubbing() -> None:
    args, hide = await resolve_handles(claims(), read(), {"id": "A1", "apiKey": {"$secret": "BANK_KEY"}}, Secrets())  # pyright: ignore[reportArgumentType]
    assert args == {"id": "A1", "apiKey": "value-of-BANK_KEY"}
    assert hide == ["value-of-BANK_KEY"]


async def test_a_function_reads_its_own_modules_team_secret_whoever_calls_it() -> None:
    """A secret belongs to the function module's team, as for a tool call: a caller in another team, or a
    service naming none, gets that team's value, never its own team's or nothing."""
    asked: list[str | None] = []

    class Recording:
        async def lookup(self, _tenant: str, team: str | None, names: list[str], **_: Any) -> dict[str, str]:
            asked.append(team)
            return {n: f"{team}-{n}" for n in names}

    for caller in (CALLER, ToolCaller(tenant_id="t1", team_id=None, sub="service:agents", kind="service")):
        token = CodeExecutor(None, SIGNER).token(
            cast(Any, {"name": "check_limit", "access": "read"}), CODE, caller, "k1", "test", module_team="team_cards"
        )
        handle = {"apiKey": {"$secret": "BANK_KEY"}}
        args, _ = await resolve_handles(run_claims(token, SIGNER), read(), handle, Recording())  # pyright: ignore[reportArgumentType]
        assert args == {"apiKey": "team_cards-BANK_KEY"}
    assert asked == ["team_cards", "team_cards"]


async def test_a_read_function_may_not_call_a_write() -> None:
    write = Resolved(
        "write", "http", None, cast(Any, {"name": "place_hold", "path": "/holds", "method": "POST", "body": None})
    )
    with pytest.raises(Unprocessable) as e:
        await resolve_handles(claims(), write, {"amount": 10}, Secrets())  # pyright: ignore[reportArgumentType]
    assert e.value.code == "write_from_read"


@pytest.mark.parametrize(
    ("resolved", "args", "code"),
    [
        (read(), {"apiKey": {"$secret": "OTHER_KEY"}}, "secret_not_bound"),
        (read(access="write", method="POST"), {"apiKey": {"$secret": "BANK_KEY"}}, "write_from_read"),
        (read(executor="mcp"), {"apiKey": {"$secret": "BANK_KEY"}}, "secret_placement"),
        (read(path="/accounts/{apiKey}"), {"apiKey": {"$secret": "BANK_KEY"}}, "secret_placement"),
        (read(), {"filter": {"key": {"$secret": "BANK_KEY"}}}, "secret_placement"),
    ],
    ids=["unbound", "write", "not-http", "in-path", "nested"],
)
async def test_a_handle_anywhere_else_is_refused(resolved: Resolved, args: dict[str, Any], code: str) -> None:
    with pytest.raises(Unprocessable) as e:
        await resolve_handles(claims(), resolved, args, Secrets())  # pyright: ignore[reportArgumentType]
    assert e.value.code == code


async def test_a_function_whose_imports_cannot_be_checked_is_refused_and_not_saved(
    engine: Any, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    """No runner to ask means the imports are unknown: a save with an import is refused 503, never kept unchecked."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    app = build_app(engine, seed, tenant, code=CodeExecutor(None, SIGNER))
    function: dict[str, Any] = {
        "name": "score",
        "description": "Scores a loan file",
        "access": "read",
        "input": [],
        "code": {"source": "import math\ndef main(i):\n    return 1"},
    }
    body: dict[str, Any] = {
        "name": "uc-no-runner",
        "displayName": "No runner",
        "type": "code",
        "endpoint": "",
        "function": function,
    }
    team = {"X-Team-Id": "team_platform"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c:
        made = await c.post("/v1/tool-modules", json=body, headers=team)
        listed = await c.get("/v1/tool-modules", params={"search": "uc-no-runner"}, headers=team)
    assert (made.status_code, made.json()["error"]["code"]) == (503, "runner_unavailable"), made.text
    assert listed.json()["data"]["data"] == [], listed.text
