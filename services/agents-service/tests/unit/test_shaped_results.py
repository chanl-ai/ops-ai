"""Shaped tool results on the chat, by failure mode: a registry operation's result never shaped, its
declared shape ignored, a shaped part lost on reload, and a legacy view turned into a part."""

from __future__ import annotations

from typing import Any

from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.gateway import GatewayToolExecutor
from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_contracts.chat import WidgetPart
from ops_service_kit.narrow import json_object
from tests.conftest import SEED

ROWS = [{"day": "2026-10-01", "opened": 3}, {"day": "2026-10-02", "opened": 5}]


class Gateway:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    async def call(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> dict[str, Any]:
        return self.data


class Directory:
    async def operations(self) -> list[OperationRef]:
        return [OperationRef("daily", "", "read", {}, False, "mod_1", "Bank", output_shape="rows")]


async def test_an_ok_result_with_no_view_is_shaped_and_honours_the_declared_shape() -> None:
    inferred = await GatewayToolExecutor(Gateway({"ok": True, "output": ROWS}), None).execute(  # type: ignore[arg-type]
        "daily", {}, key="k", approval_token=None
    )
    assert inferred.view is not None and json_object(inferred.view["part"])["shape"] == "series"
    declared = await GatewayToolExecutor(Gateway({"ok": True, "output": ROWS}), Directory()).execute(  # type: ignore[arg-type]
        "daily", {}, key="k", approval_token=None
    )
    assert declared.view is not None and json_object(declared.view["part"])["shape"] == "rows"


class SilentDirectory:
    async def operations(self) -> list[OperationRef]:
        return [OperationRef("save", "", "write", {}, False, "mod_1", "CRM", output_shape="none")]


async def test_a_result_declared_none_draws_no_card() -> None:
    # A save drew its raw "object, id, action" table above the saved card the agent shows for it.
    saved = {"saved": [{"object": "Opportunity", "id": "006A", "action": "updated"}]}
    out = await GatewayToolExecutor(Gateway({"ok": True, "output": saved}), SilentDirectory()).execute(  # type: ignore[arg-type]
        "save", {}, key="k", approval_token=None
    )
    assert out.ok and out.view is None and out.output == saved


async def test_a_knowledge_search_draws_no_card() -> None:
    # Its result was drawn as a card of counts ("passages 1 passage, answers 1 answer") above every answer.
    found = {"passages": [{"text": "A wire costs 25.00.", "itemId": "itm_1"}], "searched": ["Fees"]}
    out = await GatewayToolExecutor(Gateway({"ok": True, "output": found}), None).execute(  # type: ignore[arg-type]
        "search_knowledge", {"query": "wire fee"}, key="k", approval_token=None
    )
    assert out.ok and out.view is None and out.output == found


async def test_a_failed_call_or_a_legacy_view_is_left_alone() -> None:
    failed = await GatewayToolExecutor(Gateway({"ok": False, "output": ROWS}), None).execute(  # type: ignore[arg-type]
        "daily", {}, key="k", approval_token=None
    )
    assert failed.view is None
    legacy: dict[str, Any] = {"kind": "record", "title": "Account", "fields": []}
    kept = await GatewayToolExecutor(Gateway({"ok": True, "output": ROWS, "view": legacy}), None).execute(  # type: ignore[arg-type]
        "daily", {}, key="k", approval_token=None
    )
    assert kept.view == legacy


def test_the_builder_keeps_a_shaped_part_on_the_message_and_streams_it() -> None:
    """Thread reloads rebuild messages from the same events, so a part kept here is a part kept on reload."""
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    part: dict[str, Any] = {"type": "widget", "id": "", "shape": "rows", "data": [{"id": "T1"}]}
    call: dict[str, Any] = {
        "id": "c1",
        "tool": "list_transactions",
        "server": "Bank",
        "input": {},
        "status": "ok",
        "output": [{"id": "T1"}],
    }
    events = builder.apply("tool_call", {**call, "view": {"part": part}})
    streamed = [e for e in events if e.type == "part"]
    # A part sends every field, an unset one as null.
    assert [{k: v for k, v in p.wire().items() if v is not None} for p in builder.message.parts or []] == [
        {**part, "id": "wp_c1"}
    ]
    assert len(streamed) == 1 and json_object(streamed[0].wire()["part"])["id"] == "wp_c1"
    assert not builder.message.widgets, "no legacy widget for a shaped part"


def test_a_part_with_a_schema_is_accepted_and_sent_back_as_schema() -> None:
    """lib/types/widgets.ts carries `schema?` on every part; the wire model forbids unknown fields, so a missing field
    would refuse the first form part."""
    schema = {"type": "object", "properties": {"amount": {"type": "number"}}}
    sent = {"type": "widget", "id": "wp_1", "shape": "form", "data": {}, "schema": schema}
    back = WidgetPart.model_validate(sent).wire()
    assert {k: v for k, v in back.items() if v is not None} == sent and set(back) >= set(sent)


def test_a_card_the_agent_presents_takes_the_place_of_the_tables_its_reads_drew() -> None:
    # A prep reply drew the account query's raw table ("1 row", Name, Type, [phone]) above the brief built from it.
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    read: dict[str, Any] = {"id": "c1", "tool": "salesforce_query", "server": "CRM", "input": {}, "status": "ok"}
    table = {"type": "widget", "id": "", "shape": "rows", "data": [{"Name": "Okafor Family Trust"}]}
    builder.apply("tool_call", {**read, "output": [{"Name": "Okafor Family Trust"}], "view": {"part": table}})
    brief: dict[str, Any] = {
        "type": "widget",
        "id": "",
        "kind": "brief",
        "layout": {"type": "brief", "title": "Okafor", "sections": []},
    }
    present: dict[str, Any] = {
        "id": "c2",
        "tool": "present",
        "server": "kernel",
        "input": {},
        "status": "ok",
        "view": {"part": brief},
    }
    builder.apply("tool_call", present)
    assert [p.id for p in builder.message.parts or []] == ["wp_c2"]
    # A plain table the agent presents (a shape, not a card) leaves the read's table as it is.
    other = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m2", role="assistant", content="", at="t"))
    other.apply("tool_call", {**read, "output": [{"Name": "x"}], "view": {"part": table}})
    other.apply("tool_call", {**present, "id": "c3", "view": {"part": {**table, "id": ""}}})
    assert [p.id for p in other.message.parts or []] == ["wp_c1", "wp_c3"]


def test_a_question_or_read_back_with_quick_replies_drops_its_reads_tables() -> None:
    # A meeting log's read-back ("Update Education savings ... Save?") sat under the raw account and stage-list tables.
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    read: dict[str, Any] = {"id": "c1", "tool": "salesforce_query", "server": "CRM", "input": {}, "status": "ok"}
    table = {"type": "widget", "id": "", "shape": "rows", "data": [{"Name": "Okafor Family Trust"}]}
    builder.apply("tool_call", {**read, "output": [{"Name": "Okafor Family Trust"}], "view": {"part": table}})
    chips = {"followUps": ["Save", "Change something", "Show as form"]}
    builder.apply(
        "tool_call", {"id": "c2", "tool": "present", "server": "kernel", "input": {}, "status": "ok", "view": chips}
    )
    assert not builder.message.parts and builder.message.follow_ups == chips["followUps"], builder.message


async def test_a_code_tools_run_trace_draws_its_output_and_a_stored_one_still_reloads() -> None:
    """A code tool answers with its run trace as `view` ({"run": ...}); read as a record card it failed validation,
    so the reply dropped its connection and every reload of the thread answered 500."""
    run: dict[str, Any] = {"log": "", "calls": 0, "createMs": 3, "executeMs": 221, "trace": []}
    invoice = [{"id": "INV-2", "amount": 1500}]
    out = await GatewayToolExecutor(Gateway({"ok": True, "output": invoice, "view": {"run": run}}), None).execute(  # type: ignore[arg-type]
        "get_invoice", {}, key="k", approval_token=None
    )
    assert out.view is not None and "part" in out.view
    stored: dict[str, Any] = {"id": "c1", "tool": "get_invoice", "server": "AP", "input": {}, "status": "ok"}
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    builder.apply("tool_call", {**stored, "output": invoice, "view": {"run": run}})
    assert [c.id for c in builder.message.tool_calls or []] == ["c1"] and not builder.message.widgets
