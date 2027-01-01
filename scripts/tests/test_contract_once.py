"""The response contract is built once per app shape for a test session, by failure mode: a cached contract checks a
response against another app's document and lets a broken body through, or does not know a route only the second app
includes and skips it; a route left out of the document on purpose sends a field its declared type does not name, or
its refusal fails for a status it never declared; a cache that never hits leaves every test paying for a fresh document
again; a key that holds each app's handlers never hits for handlers defined inside the app's factory, and keeps every
such app alive to the end of the session; a test file builds its own contract per test, putting the cost back."""

from __future__ import annotations

import asyncio
import gc
import re
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, ConfigDict

from ops_service_kit.contract import Contract, contract_for, response_checker
from ops_service_kit.testapps import release_app_caches

ROOT = Path(__file__).resolve().parents[2]


class Named(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class Counted(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    count: int


async def thing() -> dict[str, object]:
    return {"name": "n"}


def app_with(model: type[BaseModel]) -> FastAPI:
    app = FastAPI()
    app.add_api_route("/thing", thing, methods=["GET"], response_model=model)
    return app


def answered(body: object, status: int = 200) -> httpx.Response:
    request = httpx.Request("GET", "http://t/thing")
    return httpx.Response(status, json=body, request=request)


def test_apps_of_one_shape_share_one_contract() -> None:
    assert contract_for(app_with(Named)) is contract_for(app_with(Named))


def test_a_body_that_breaks_its_own_apps_schema_fails_even_when_a_like_app_was_checked_first() -> None:
    # The same path, method and handler under another response model: the cached contract of the first must not
    # stand in for the second, or a body missing `count` would pass.
    asyncio.run(response_checker(app_with(Named))(answered({"name": "n"})))
    with pytest.raises(AssertionError, match="does not match its schema"):
        asyncio.run(response_checker(app_with(Counted))(answered({"name": "n"})))


def test_a_second_app_of_the_same_shape_still_fails_a_broken_body() -> None:
    asyncio.run(response_checker(app_with(Named))(answered({"name": "n"})))
    with pytest.raises(AssertionError, match="does not match its schema"):
        asyncio.run(response_checker(app_with(Named))(answered({"name": "n", "extra": 1})))


def test_a_second_app_is_checked_on_the_routes_only_it_includes() -> None:
    # Both apps hold /thing themselves; only the second includes a router, whose routes FastAPI keeps nested.
    asyncio.run(response_checker(app_with(Named))(answered({"name": "n"})))
    second, router = app_with(Named), APIRouter()
    router.add_api_route("/counted", thing, methods=["GET"], response_model=Counted)
    second.include_router(router, prefix="/v1")
    reply = httpx.Response(200, json={"name": "n"}, request=httpx.Request("GET", "http://t/v1/counted"))
    with pytest.raises(AssertionError, match="does not match its schema"):
        asyncio.run(response_checker(second)(reply))


def test_a_route_left_out_of_the_document_is_checked_against_its_declared_type() -> None:
    app = FastAPI()
    app.add_api_route("/thing", thing, methods=["GET"], response_model=Named, include_in_schema=False)
    check = response_checker(app)
    asyncio.run(check(answered({"name": "n"})))
    with pytest.raises(AssertionError, match=r"does not match its schema.*extra"):
        asyncio.run(check(answered({"name": "n", "extra": 1})))
    asyncio.run(check(answered({"error": {"code": "not_found"}}, 404)))  # the route declares its success reply only
    assert app.openapi()["paths"] == {}, "the check must not put the route in the document"


class Store:
    """What an app factory hands its handlers. It refers to the app, as a store or a sign-in rig does."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.row: dict[str, object] = {"name": "n"}


def built(
    model: type[BaseModel] = Named,
    status_code: int = 200,
    responses: dict[int | str, dict[str, Any]] | None = None,
) -> FastAPI:
    """An app whose handler is defined here, so every app has its own function object, closed over its own store."""
    app = FastAPI()
    store = Store(app)

    async def thing() -> dict[str, object]:
        return dict(store.row)

    app.add_api_route(
        "/thing", thing, methods=["GET"], response_model=model, status_code=status_code, responses=responses
    )
    return app


def test_apps_whose_handlers_are_defined_in_their_factory_share_one_contract_and_are_freed() -> None:
    contracts: set[Contract] = set()
    apps: list[weakref.ref[FastAPI]] = []
    for _ in range(20):
        app = built()
        contracts.add(contract_for(app))
        apps.append(weakref.ref(app))
        del app
    # FastAPI's own per-handler caches hold each closure too; with those let go, only the contract cache can.
    release_app_caches()
    gc.collect()
    alive = sum(1 for ref in apps if ref() is not None)
    assert (len(contracts), alive) == (1, 0), (
        f"20 apps of one factory got {len(contracts)} contracts and {alive} of them are still alive: "
        "the contract's key must not hold an app's handler, whose closure holds the app"
    )


@pytest.mark.parametrize(
    ("accepting", "refusing", "status", "refusal"),
    [
        pytest.param(built, lambda: built(model=Counted), 200, "does not match its schema", id="response model"),
        pytest.param(built, lambda: built(status_code=201), 200, "which it does not document", id="status code"),
        pytest.param(
            lambda: built(responses={404: {"model": Named}}),
            built,
            404,
            "which it does not document",
            id="extra documented responses",
        ),
    ],
)
def test_apps_of_one_factory_that_document_different_replies_keep_their_own_contracts(
    accepting: Callable[[], FastAPI], refusing: Callable[[], FastAPI], status: int, refusal: str
) -> None:
    # The handlers share module and name, so only what the route documents tells the two apps apart: a reply the
    # first app documents must still be refused by the second after the first was checked.
    first, second = accepting(), refusing()
    assert contract_for(first) is not contract_for(second)
    reply = httpx.Response(status, json={"name": "n"}, request=httpx.Request("GET", "http://t/thing"))
    asyncio.run(response_checker(first)(reply))
    with pytest.raises(AssertionError, match=refusal):
        asyncio.run(response_checker(second)(reply))


BUILDS_OWN = re.compile(r"\bContract\(")


def own_contracts(root: Path) -> list[str]:
    """Test files that build a contract themselves instead of through response_checker's session cache."""
    found: list[str] = []
    for path in sorted(root.glob("**/tests/**/*.py")):
        if path.name == "contract.py" or "/node_modules/" in str(path) or "/.venv/" in str(path):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if BUILDS_OWN.search(line):
                found.append(f"{path.relative_to(root)}:{n}")
    return found


def test_the_guard_finds_a_test_that_builds_its_own_contract(tmp_path: Path) -> None:
    planted = tmp_path / "services" / "x" / "tests" / "test_planted.py"
    planted.parent.mkdir(parents=True)
    planted.write_text("from ops_service_kit.contract import Contract\n\ncontract = Contract(app)\n", encoding="utf-8")
    assert own_contracts(tmp_path) == ["services/x/tests/test_planted.py:3"]


def test_no_test_builds_its_own_contract() -> None:
    assert own_contracts(ROOT / "services") + own_contracts(ROOT / "packages") == [], (
        "build the contract through ops_service_kit.contract.response_checker, which builds it once per app shape"
    )
