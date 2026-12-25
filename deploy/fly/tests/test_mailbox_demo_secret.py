"""The staging mailbox demo reads Settings > Secrets as tools-service answers it: one page on the shared list contract
(`{"data": [...], "pagination": {...}}`), searched by name, never a bare array."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

DEMO = Path(__file__).parents[1] / "staging" / "mailbox_demo.py"


def _demo() -> Any:
    sys.path.insert(0, str(DEMO.parent))  # it imports its neighbour stg_env by name
    spec = importlib.util.spec_from_file_location("mailbox_demo", DEMO)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> tuple[bool, list[httpx.Request]]:
    """`mailbox_secret("MAILBOX_KEY", None)` against a Secrets list holding `names`; the requests it sent."""
    demo = _demo()
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        search = request.url.params.get("search")
        rows = [{"name": n} for n in names if not search or search.lower() in n.lower()]
        page = {"page": 1, "pageSize": 20, "total": len(rows), "totalPages": 1, "hasNext": False, "hasPrev": False}
        return httpx.Response(200, json={"success": True, "data": {"data": rows, "pagination": page}})

    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Client(transport=transport).get(url, **kw))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    monkeypatch.setattr(demo, "FAILED", [])
    stage = object.__new__(demo.Demo)
    stage.ops = "team_ops"
    stage.as_admin = lambda team: {}  # pyright: ignore[reportUnknownLambdaType]
    stage.url = lambda service, path: f"http://tools.invalid{path}"  # pyright: ignore[reportUnknownLambdaType]
    return stage.mailbox_secret("MAILBOX_KEY", None), seen


def test_a_secret_on_the_page_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    found, _ = _run(monkeypatch, ["OTHER_KEY", "MAILBOX_KEY"])
    assert found


def test_the_list_is_searched_by_the_secrets_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """A team with more secrets than one page holds still finds its own: the name goes in `search`."""
    _, seen = _run(monkeypatch, ["MAILBOX_KEY"])
    assert seen[0].url.params.get("search") == "MAILBOX_KEY"
    assert seen[0].url.params.get("teamId") == "team_ops"


def test_a_secret_whose_name_only_contains_the_name_is_not_it(monkeypatch: pytest.MonkeyPatch) -> None:
    found, _ = _run(monkeypatch, ["MAILBOX_KEY_OLD"])
    assert not found
