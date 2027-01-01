"""`share_routes`: a suite's apps resolve a router's routes once, and an app never answers with another app's wiring."""

from __future__ import annotations

import gc
import weakref
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi import routing as fastapi_routing
from fastapi.testclient import TestClient

from ops_service_kit.testapps import share_routes

routing: Any = fastapi_routing
router = APIRouter()


def caller() -> str:
    return "the signed-in person"


def refuse() -> None:
    raise HTTPException(403, "refused")


@router.get("/who")
def who(name: str = Depends(caller)) -> dict[str, str]:
    return {"name": name}


@pytest.fixture(autouse=True)
def _shared(monkeypatch: pytest.MonkeyPatch) -> None:
    included = routing._IncludedRouter
    # Put back after the test, so the rest of this suite runs on FastAPI as it ships.
    monkeypatch.setattr(included, "_build_effective_context", included._build_effective_context)
    assert share_routes(), "this FastAPI builds routes another way: every agents test resolves all of them again"


def app(*dependencies: Any) -> FastAPI:
    made = FastAPI()
    made.include_router(router, dependencies=[Depends(d) for d in dependencies])
    return made


def test_an_app_keeps_its_own_overrides_and_dependencies_and_none_outlives_its_test() -> None:
    first, second, guarded = app(), app(), app(refuse)
    second.dependency_overrides[caller] = lambda: "a stand-in"
    assert TestClient(first).get("/who").json() == {"name": "the signed-in person"}
    assert TestClient(second).get("/who").json() == {"name": "a stand-in"}
    assert TestClient(guarded).get("/who").status_code == 403
    assert TestClient(app()).get("/who").json() == {"name": "the signed-in person"}
    gone = weakref.ref(first)
    del first
    gc.collect()
    assert gone() is None


def test_the_second_app_resolves_no_route_again(monkeypatch: pytest.MonkeyPatch) -> None:
    TestClient(app()).get("/who")
    resolved: list[object] = []
    resolve = routing._populate_api_route_state

    def counted(route: Any, path: str, *args: Any, **kw: Any) -> None:
        resolved.append(path)
        resolve(route, path, *args, **kw)

    monkeypatch.setattr(routing, "_populate_api_route_state", counted)
    assert TestClient(app()).get("/who").status_code == 200
    assert resolved == []
