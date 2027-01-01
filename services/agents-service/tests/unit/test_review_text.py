"""A paused step's calls in a reviewer's words, by failure mode: a tool name, a raw key or a raw float in the
question; a reviewer card template left unfilled because the call spells its keys differently; an options step
asking about one option only; and the decision's document not found when the workflow nests its file id."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from ops_agents.activities.tool_directory import ToolsUnavailable
from ops_agents.api.review_text import describe_call, input_rows, question, source_file
from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import json_object

HOLD: Json = {"tool": "place_hold", "input": {"account_id": "CHQ-2219", "amount": 3250.0, "reason": "NS-2026-GN-01187"}}
SCHEMA = {"properties": {"accountId": {"type": "string"}, "amount": {"type": "number"}, "reason": {"type": "string"}}}


class _Ops:
    def __init__(self, ops: list[Any] | None) -> None:
        self._ops = ops

    async def operations(self) -> list[Any]:
        if self._ops is None:
            raise ToolsUnavailable("The tools service cannot be reached.")
        return self._ops


def _rt(template: Any = None, ops: list[Any] | None = None) -> Any:
    tool = SimpleNamespace(approval=template, input_schema=SCHEMA, description="") if template else None

    def found(_name: str) -> Any:
        return tool

    return SimpleNamespace(catalog=SimpleNamespace(tool=found), directory=lambda: _Ops(ops))


@pytest.mark.parametrize(("read", "account"), [(True, "Account"), (False, "Account id")], ids=["listed", "list down"])
@pytest.mark.asyncio
async def test_without_a_card_a_call_is_worded_from_its_schema_with_no_tool_name_key_or_raw_float(
    read: bool, account: str
) -> None:
    op = SimpleNamespace(
        name="place_hold", input_schema={"properties": {"account_id": {"title": "Account"}}}, description=""
    )
    said = await describe_call(_rt(ops=[op] if read else None), HOLD, currency="CAD", money_key="amount")
    sentence = f"Place hold: {account.lower()} CHQ-2219, amount 3,250.00 CAD, reason NS-2026-GN-01187"
    assert said["sentence"] == sentence and [f["label"] for f in said["fields"]] == [account, "Amount", "Reason"]
    assert "place_hold" not in said["sentence"] and "3250.0" not in said["sentence"] and "_" not in said["sentence"]


@pytest.mark.parametrize(
    ("sent", "amount", "row", "reason"),
    [
        ({}, "3,250.00 CAD", "3,250.00 CAD", "NS-2026-GN-01187"),
        ({"amount": 10.005, "unit_code": "", "reason": ""}, "10.005 CAD", "10.005 CAD unit code (empty)", "(empty)"),
    ],
    ids=["whole cents", "a part of a cent and two empty inputs"],
)
@pytest.mark.asyncio
async def test_a_reviewer_card_fills_from_a_call_that_spells_its_keys_differently(
    sent: Json, amount: str, row: str, reason: str
) -> None:
    card = SimpleNamespace(
        title="Hold {amount} on account {accountId}",
        action="Hold {amount} on {accountId}",
        consequence="The customer cannot withdraw these funds until the hold is released.",
        summary="{reason}",
        fields=[("Account", "{accountId}"), ("Amount", "{amount} {unitCode}")],
    )
    call: Json = {**HOLD, "input": {**json_object(HOLD["input"]), **sent}}
    said = await describe_call(_rt(card), call, currency="CAD", money_key="amount")
    assert said["sentence"] == f"Hold {amount} on account CHQ-2219"
    rows = [(f["label"], f["value"]) for f in said["fields"]]
    assert rows == [("Account", "CHQ-2219"), ("Amount", row), ("Reason", reason)]


@pytest.mark.asyncio
async def test_an_input_only_the_title_names_is_a_row() -> None:
    card = SimpleNamespace(
        title="Hold {amount} on account {accountId}",
        action="Hold {amount}",
        consequence="The customer cannot withdraw these funds until the hold is released.",
        summary="{reason}",
        fields=[("Why", "{reason}")],
    )
    said = await describe_call(_rt(card), HOLD, currency="CAD", money_key="amount")
    rows = [(f["label"], f["value"]) for f in said["fields"]]
    assert rows == [("Why", "NS-2026-GN-01187"), ("Account id", "CHQ-2219"), ("Amount", "3,250.00 CAD")]


@pytest.mark.asyncio
async def test_a_machine_id_is_a_row_not_a_word_and_the_operations_description_says_what_it_does() -> None:
    op = SimpleNamespace(
        name="apply_tool_access", input_schema={}, description="Grants or refuses the access. Internal."
    )
    call: Json = {
        "tool": "apply_tool_access",
        "input": {"moduleId": "mod_core_banking", "approvalId": "apr_f150a1", "decision": "approved"},
    }
    said = await describe_call(_rt(ops=[op]), call, currency=None, money_key=None)
    assert said["sentence"] == "Apply tool access: decision approved"
    assert [f["value"] for f in said["fields"]] == ["mod_core_banking", "apr_f150a1", "approved"]
    assert said["consequence"] == "Grants or refuses the access."


ACCOUNTS: JsonList = [{"id": "CHQ-2219", "balance": 5000.0}]
HOLD_INPUT: Json = {"document": {"name": "Marcus Bell", "amount": 3250}, "accounts": ACCOUNTS}


@pytest.mark.asyncio
async def test_a_call_carrying_a_list_of_objects_reads_as_rows() -> None:
    """A tool input that is a list of records (accounts on a hold) used to 500 the run page: object_rows assumed a
    dict. Chat flattened the same list into one string. Both now expand one row per field."""
    op = SimpleNamespace(name="compute_levy_hold", input_schema={}, description="Works out the hold.")
    said = await describe_call(
        _rt(ops=[op]), {"tool": "compute_levy_hold", "input": HOLD_INPUT}, currency=None, money_key=None
    )
    rows = {f["label"]: f["value"] for f in said["fields"]}
    assert rows["Document · Name"] == "Marcus Bell"
    assert rows["Accounts · 1 · Id"] == "CHQ-2219"
    assert rows["Accounts · 1 · Balance"] == "5,000"
    chat = {f["label"]: f["value"] for f in input_rows(HOLD_INPUT)}
    assert chat["Accounts · 1 · Id"] == "CHQ-2219"
    assert "5,000" in chat["Accounts · 1 · Balance"]


def test_a_step_with_options_asks_which_one_for_whom() -> None:
    assert (
        question(options=["Hold", "Flag"], first=None, customer="Marcus Bell", title="Levy notice")
        == "Hold or flag for Marcus Bell?"
    )
    assert (
        question(options=["Approve", "Reject"], first=None, customer="", title="Tool access request")
        == "Tool access request: approve or reject?"
    )
    assert (
        question(options=[], first={"sentence": "Hold 3,250.00 CAD on account CHQ-2219"}, customer="", title="t")
        == "Hold 3,250.00 CAD on account CHQ-2219?"
    )


def test_the_decisions_file_is_found_wherever_the_workflow_nested_it() -> None:
    assert source_file({"record": {"name": "Marcus Bell", "documentFileId": "fil_9a8b7c"}}, None) == "fil_9a8b7c"
    assert source_file({"note": "fil_ is not a file", "id": "case_1"}, {"accountId": "CHQ-2219"}) is None
