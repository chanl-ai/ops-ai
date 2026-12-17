"""Uploading a `@tool` function: the text sent is what the sandbox can run alone, and what it could not run is refused
before any request."""

from __future__ import annotations

import asyncio
import math
import subprocess
import sys
from typing import Any

import pytest
from ops_ai import AsyncOpsAI, ToolRefused, tool
from ops_ai._tools import code_body, publish

RATE = 0.05


@tool
def score(amount: float, months: int, notes: list[str] | None = None) -> dict[str, Any]:
    """Scores a loan file by its monthly payment.

    Only the first paragraph is the tool's description."""
    payment = math.ceil(amount / months)
    return {"payment": payment, "notes": len(notes or [])}


@tool(access="write")
def uses_a_constant(amount: float) -> float:
    return amount * RATE


@tool
def untyped(amount) -> float:
    return amount


def test_the_upload_runs_alone_with_named_parameters_from_one_input() -> None:
    body = code_body(score)
    namespace: dict[str, Any] = {}
    exec(body["code"]["source"], namespace)
    assert namespace[body["code"]["entry"]]({"amount": 1000.0, "months": 12}) == {"payment": 84, "notes": 0}
    # Only the imports the function reads travel: not the decorator's, which the sandbox could not import.
    assert "ops_ai" not in body["code"]["source"] and "import math\n" in body["code"]["source"]
    assert "@tool" not in body["code"]["source"] and body["code"]["secrets"] == [] == body["code"]["bindings"]
    assert body["input"] == [
        {"name": "amount", "type": "number", "required": True},
        {"name": "months", "type": "integer", "required": True},
        {"name": "notes", "type": "array", "required": False},
    ]
    assert body["description"] == "Scores a loan file by its monthly payment." and body["access"] == "read"


def test_what_the_sandbox_could_not_run_is_refused_before_any_request() -> None:
    class NoCalls:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"called {name}")

    with pytest.raises(ToolRefused, match="RATE"):
        publish(NoCalls(), uses_a_constant)
    with pytest.raises(ToolRefused, match="amount"):
        publish(NoCalls(), untyped)
    with pytest.raises(ToolRefused, match="secrets"):
        publish(NoCalls(), score, secrets=["BANK_KEY"])


def test_importing_the_sdk_loads_no_plugin_sdk_dependency() -> None:
    probe = "import sys, ops_ai; print(sorted(m for m in ('pydantic', 'yaml', 'jinja2') if m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


class _AsyncTools:
    """An async transport's tools service: no module named `score` yet, so the first upload makes one."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def tool_modules_list(self, **query: Any) -> dict[str, Any]:
        self.calls.append("list")
        return {"data": []}

    async def tool_modules_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(f"create {body['name']} {body['type']}")
        return {"id": "tm_1"}

    async def tool_modules_request_review(self, module_id: str, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(f"review {module_id}")
        return {"versions": [{"version": "1.0.0", "status": "in_review"}]}


def test_the_async_client_uploads_and_answers_as_the_sync_one_does() -> None:
    ops = AsyncOpsAI(base_url="http://ops.test", api_key="k")
    fake = _AsyncTools()
    ops.tools._raw = type("Raw", (), {"tools": fake})()
    out = asyncio.run(ops.tools.publish(score))
    assert out == {"moduleId": "tm_1", "version": "1.0.0", "status": "in_review"}
    assert fake.calls == ["list", "create score code", "review tm_1"]
    with pytest.raises(ToolRefused, match="RATE"):
        asyncio.run(ops.tools.publish(uses_a_constant))
    assert len(fake.calls) == 3
