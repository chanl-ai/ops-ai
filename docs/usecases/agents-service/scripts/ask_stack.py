"""uc-1017's services and workflow, shared by its two layers: platform-service sign-in, agents-service and a workflow
worker. No step of the workflow calls a model."""

from __future__ import annotations

import secrets
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx
from apps_walk import AUTH
from usecase_harness import agents, engine_worker, platform

WID = f"ask_account_{secrets.token_hex(3)}"
PROMPT = f"Which account does dispute {secrets.token_hex(2)} concern?"
ANSWER = "The joint savings one"
REQUEST = {"body": "A card payment I did not make."}


def _step(node: str, kind: str, name: str, **parameters: Any) -> dict[str, Any]:
    return {"id": node, "type": kind, "typeVersion": 1, "name": name, "parameters": parameters}


def _wire(source: str, port: str, target: str) -> dict[str, Any]:
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": "in"}}


def definition() -> dict[str, Any]:
    """A request, one Ask step, and an end for each way it can go on: an answer, or nobody answering in an hour."""
    return {
        "schemaVersion": 2,
        "id": WID,
        "name": WID,
        "nodes": [
            _step("start", "ops.trigger.request", "Start"),
            _step("ask", "ops.flow.ask", "Ask which account", prompt=PROMPT, timeoutSeconds=3600),
            _step("answered", "ops.flow.end", "Answered", outcome="answered"),
            _step("unanswered", "ops.flow.end", "Nobody answered", outcome="unanswered"),
        ],
        "connections": [
            _wire("start", "payload", "ask"),
            _wire("ask", "replied", "answered"),
            _wire("ask", "timedOut", "unanswered"),
        ],
    }


@contextmanager
def ask_stack(name: str) -> Generator[tuple[httpx.Client, httpx.Client]]:
    """(agents API, platform API)."""
    with (
        platform() as (people, _inner),
        agents(env=AUTH) as api,
        engine_worker(name, {"OPS_PLATFORM_URL": AUTH["OPS_PLATFORM_URL"]}),
    ):
        yield api, people
