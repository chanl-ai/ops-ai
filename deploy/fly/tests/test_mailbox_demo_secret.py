"""The court order demo's setup reads Settings > Secrets as tools-service answers it: one page on the shared list
contract (`{"data": [...], "pagination": {...}}`), searched by name, never a bare array."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPTS = Path(__file__).parents[3] / "scripts"


def _run(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> tuple[bool, list[httpx.Request]]:
    """`has_secret(security, "team_ops", "MAILBOX_KEY")` against a Secrets list holding `names`; the requests."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    installer: Any = importlib.import_module("sample_team")
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        search = request.url.params.get("search")
        rows = [{"name": n} for n in names if not search or search.lower() in n.lower()]
        page = {"page": 1, "pageSize": 20, "total": len(rows), "totalPages": 1, "hasNext": False, "hasPrev": False}
        return httpx.Response(200, json={"success": True, "data": {"data": rows, "pagination": page}})

    tools = httpx.Client(transport=httpx.MockTransport(answer), base_url="http://tools.invalid")

    def security(service: str) -> httpx.Client:
        assert service == "tools"
        return tools

    return installer.has_secret(security, "team_ops", "MAILBOX_KEY"), seen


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
