"""The `opsai` shared options and list output, by failure mode: `--profile`, `--team`, `--base-url`, `--json` or
`--quiet` is refused or dropped in one area though another takes it, before or after the verb; a value given after the
verb loses to the one before it; a verb an area adds without asking for the options takes none; a list floods the
terminal with every field where a person wanted to see what is there; an empty list prints brackets; and `--json`
stops printing the whole answer a script reads."""

from __future__ import annotations

import argparse
import json
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai._cli import common
from ops_ai.cli import AREAS, main

# Area -> (the module under ops_ai._cli whose `client` the area calls, a verb with the fewest arguments that builds a
# client). Left out: `login` has no verb and builds no client (it signs in); `plugin` is forwarded to the plugin kit,
# another package with its own options; `test-data` signs in as each seeded person through `--as` on a local stack
# and never reads a profile.
VERBS: dict[str, tuple[str, list[str]]] = {
    "workflows": ("workflows", ["types"]),
    "agents": ("agents", ["list"]),
    "chat": ("chat", ["agents"]),
    "resources": ("resources", ["list", "app_1"]),
    "templates": ("templates", ["list"]),
    "skills": ("skills", ["list"]),
    "guardrails": ("catalog", ["list"]),
    "widgets": ("catalog", ["list"]),
    "threads": ("catalog", ["list"]),
    "kb": ("kb", ["bases"]),
    "apps": ("apps", ["list"]),
    "connectors": ("connectors", ["list"]),
    "tools": ("tools", ["list"]),
    "secrets": ("secrets", ["list"]),
    "egress": ("secrets", ["list"]),
    "policies": ("secrets", ["get", "policy_1"]),
    "runs": ("runs", ["list"]),
    "tasks": ("runs", ["list"]),
    "cases": ("records", ["list"]),
    "files": ("records", ["list"]),
    "documents": ("records", ["types"]),
    "people": ("people", ["me"]),
    "models": ("people", ["aliases"]),
    "batches": ("batches", ["get", "batch_1"]),
    "jobs": ("jobs", ["list"]),
    "memories": ("memories", ["list"]),
    "audit": ("audit", ["export"]),
    "risk": ("risk", ["lines", "list"]),
}
LEFT_OUT = {"login", "logout", "plugin", "test-data"}

BEFORE = ["--profile", "p_before", "--team", "team_before", "--base-url", "https://before.test"]
AFTER = ["--profile", "p_after", "--team", "team_after", "--base-url", "https://after.test"]


class _Stop(Exception):
    """Ends the command once the handler has asked for its client."""


def _received(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], area: str, argv: list[str]
) -> argparse.Namespace:
    """What the area's handler was given when it asked for its client; a usage error fails with what it printed."""
    seen: list[argparse.Namespace] = []

    def record(ns: argparse.Namespace) -> OpsAI:
        seen.append(ns)
        raise _Stop("stop")

    monkeypatch.setattr(f"ops_ai._cli.{VERBS[area][0]}.client", record)
    try:
        main([area, *argv])
    except SystemExit as stop:
        pytest.fail(f"opsai {area} {' '.join(argv)} exits {stop.code}: {capsys.readouterr().err.strip()}")
    assert len(seen) == 1, f"opsai {area} {' '.join(argv)} asked for a client {len(seen)} times"
    return seen[0]


def _chosen(ns: argparse.Namespace) -> tuple[Any, ...]:
    return (ns.profile, ns.team, ns.base_url, ns.as_json, ns.quiet)


def test_the_table_names_every_area_that_has_a_verb_and_builds_a_client() -> None:
    """A new area with no row here would have its shared options checked by nothing."""
    assert set(VERBS) == set(AREAS) - LEFT_OUT


@pytest.mark.parametrize("area", sorted(VERBS))
def test_shared_options_before_the_verb_reach_the_handler(
    area: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A guard, green before the shared parser changes: the one parser must not lose what every area takes today."""
    ns = _received(monkeypatch, capsys, area, [*BEFORE, "--json", "--quiet", *VERBS[area][1]])
    assert _chosen(ns) == ("p_before", "team_before", "https://before.test", True, True)


@pytest.mark.parametrize("area", sorted(VERBS))
def test_shared_options_after_the_verb_reach_the_handler(
    area: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ns = _received(monkeypatch, capsys, area, [*VERBS[area][1], *AFTER, "--json", "--quiet"])
    assert _chosen(ns) == ("p_after", "team_after", "https://after.test", True, True)


@pytest.mark.parametrize("area", sorted(VERBS))
def test_an_option_after_the_verb_wins_over_the_same_option_before_it(
    area: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--json` and `--quiet` are on when given in either place: one is given only before, the other only after."""
    ns = _received(monkeypatch, capsys, area, [*BEFORE, "--json", *VERBS[area][1], *AFTER, "--quiet"])
    assert _chosen(ns) == ("p_after", "team_after", "https://after.test", True, True)


def test_a_verb_added_without_asking_takes_the_shared_options_and_so_does_a_verb_below_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The verbs the table does not name: an area that forgets to ask for the options on one verb still gets them."""
    ap = common.parser("opsai things", "Things.")
    verbs = ap.add_subparsers(dest="verb", required=True)
    verbs.add_parser("show")
    verbs.add_parser("watch").add_subparsers(dest="inner", required=True).add_parser("list")
    for argv in (["show", "--profile", "p", "--json"], ["watch", "list", "--profile", "p", "--json"]):
        try:
            ns = ap.parse_args(["--team", "team_before", *argv])
        except SystemExit:
            pytest.fail(f"opsai things {' '.join(argv)}: {capsys.readouterr().err.strip()}")
        assert (ns.profile, ns.team, ns.as_json, ns.quiet) == ("p", "team_before", True, False), argv


def _answers(monkeypatch: pytest.MonkeyPatch, module: str, data: Any) -> None:
    """The area's client, every call answered with `data` in the API's envelope."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": data})

    ops = OpsAI(
        api_key="ok_t",
        base_url="https://ops.test",
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    def client(_ns: argparse.Namespace) -> OpsAI:
        return ops

    monkeypatch.setattr(f"ops_ai._cli.{module}.client", client)


INSTRUCTIONS = "You answer questions about open cases. " * 40
AGENTS: list[dict[str, Any]] = [
    {"id": "ag_1", "name": "Case helper", "role": "support", "instructions": INSTRUCTIONS, "tools": ["tl_1"]},
    {"id": "ag_2", "name": "Levy reader", "role": "finance", "instructions": INSTRUCTIONS, "tools": []},
]


def test_agents_list_prints_one_short_line_per_agent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _answers(monkeypatch, "agents", AGENTS)
    assert main(["agents", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(AGENTS), lines
    for agent, line in zip(AGENTS, lines, strict=True):
        assert agent["id"] in line and agent["name"] in line, line
        assert "You answer questions" not in line and len(line) < 200, line


def test_agents_list_json_prints_the_whole_answer_as_one_json_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A guard, green before the default output changes: a script that reads today's `--json` reads the same bytes
    after it. It fails when `--json` prints the table (no instructions, not JSON) or the indented form."""
    _answers(monkeypatch, "agents", AGENTS)
    assert main(["agents", "list", "--json"]) == 0
    out = capsys.readouterr().out
    assert out == json.dumps(AGENTS, default=str) + "\n"
    assert json.loads(out)[0]["instructions"] == INSTRUCTIONS


def test_an_empty_agents_list_says_none(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _answers(monkeypatch, "agents", [])
    assert main(["agents", "list"]) == 0
    assert capsys.readouterr().out == "(none)\n"


def test_workflows_types_prints_one_line_per_type_and_json_keeps_the_schema(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    schema = {"type": "object", "properties": {"prompt": {"type": "string", "description": "What to ask the model"}}}
    types: list[dict[str, Any]] = [
        {"id": "agent.ask", "label": "Ask an agent", "group": "ai", "parameters": schema},
        {"id": "human.task", "label": "Human Task", "group": "people", "parameters": schema},
    ]
    _answers(monkeypatch, "workflows", types)
    # `--json` before the verb: the only place `workflows` takes it before the shared parser reaches its verbs.
    assert main(["workflows", "--json", "types"]) == 0
    assert capsys.readouterr().out == json.dumps(types, default=str) + "\n"
    assert main(["workflows", "types"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(types), lines
    for kind, line in zip(types, lines, strict=True):
        assert kind["id"] in line and kind["label"] in line, line
        assert "properties" not in line and "What to ask the model" not in line, line


def test_people_me_prints_who_and_which_teams_and_json_keeps_the_permissions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    me: dict[str, Any] = {
        "user": {"id": "u_1", "name": "Nadia Rahman", "email": "n.rahman@harborpine.example"},
        "teams": [
            {"id": "team_ops", "name": "Operations", "role": "builder"},
            {"id": "team_fin", "name": "Finance", "role": "viewer"},
        ],
        "tenantId": "tn_1",
        "permissions": {"cells": {"agents.publish": True, "tools.review": False, "workflows.run": True}},
        "policies": {"chat.retention_days": 30},
        "flags": [{"key": "risk_lab", "on": True}],
    }
    _answers(monkeypatch, "people", me)
    assert main(["people", "me", "--json"]) == 0
    assert capsys.readouterr().out == json.dumps(me, default=str) + "\n"
    assert main(["people", "me"]) == 0
    out = capsys.readouterr().out
    for shown in ("Nadia Rahman", "n.rahman@harborpine.example", "Operations", "Finance"):
        assert shown in out, out
    for hidden in ("agents.publish", "tools.review", "permissions", "chat.retention_days", "risk_lab"):
        assert hidden not in out, out
    assert len(out.splitlines()) <= 6, out
