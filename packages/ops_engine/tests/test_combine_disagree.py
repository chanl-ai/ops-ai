"""Combine facts' disagree port, by failure mode: sources that disagree going on by `out` when the step asks
for its own way; sources that agree taken down `disagree`; the port offered when the step did not ask for it; and the
field picker not knowing the port; and an amount written short (1.2m) set beside the same amount in full."""

from __future__ import annotations

from typing import Any

from ops_engine.compiler import data_combine
from ops_engine.definition import NodeInstance
from ops_engine.node_types import default_registry
from ops_engine.shapes import BUILDERS
from tests.test_extract_read import Lookups
from tests.test_switch_combine import call

COMBINE = default_registry().get("ops.data.combine", 1)
LETTER: dict[str, object] = {"debtor": "Marcus Bell", "balance": "1,200.00"}
BANK_AGREES: dict[str, object] = {"debtor": "marcus bell", "balance": 1200}
BANK_DIFFERS: dict[str, object] = {"debtor": "Marcus Bell", "balance": 950}


def params(bank: dict[str, object], on: str | None) -> dict[str, Any]:
    p: dict[str, Any] = {
        "sources": [{"name": "letter", "values": LETTER}, {"name": "bank", "values": bank}],
        "fields": [{"field": "balance", "type": "money"}],
    }
    return p | ({"onDisagreement": on} if on else {})


def test_the_disagree_port_exists_only_when_the_step_asks_for_it() -> None:
    assert COMBINE.output_ports(params(BANK_AGREES, None)) == ["out"]
    assert COMBINE.output_ports(params(BANK_AGREES, "continue")) == ["out"]
    assert COMBINE.output_ports(params(BANK_AGREES, "port")) == ["out", "disagree"]


async def test_sources_that_disagree_leave_by_disagree_and_sources_that_agree_go_on() -> None:
    differs = await data_combine(call("ops.data.combine", params(BANK_DIFFERS, "port")))
    agrees = await data_combine(call("ops.data.combine", params(BANK_AGREES, "port")))
    unasked = await data_combine(call("ops.data.combine", params(BANK_DIFFERS, None)))
    assert differs.port == "disagree" and [c["field"] for c in differs.out["conflicts"]] == ["balance"], differs
    assert agrees.port == "out" and agrees.out["hasConflicts"] is False, agrees
    assert unasked.port == "out" and unasked.out["hasConflicts"] is True, "without the option it goes on, as today"


async def test_the_field_picker_offers_the_same_values_on_the_disagree_port() -> None:
    node = NodeInstance.model_validate(
        {"id": "combine", "type": "ops.data.combine", "typeVersion": 1, "parameters": params(BANK_AGREES, "port")}
    )
    shaped = await BUILDERS[COMBINE.executor](node, COMBINE, Lookups())  # type: ignore[arg-type]
    assert set(shaped) == {"out", "disagree"} and shaped["disagree"] == shaped["out"], shaped


async def test_a_short_amount_agrees_with_the_same_amount_in_full_and_not_across_currencies() -> None:
    async def disagree(letter: object, bank: object, kind: str | None = "money") -> bool:
        sources = [{"name": "letter", "values": {"balance": letter}}, {"name": "bank", "values": {"balance": bank}}]
        fields = [{"field": "balance", "type": kind} if kind else {"field": "balance"}]
        out = await data_combine(call("ops.data.combine", {"sources": sources, "fields": fields}))
        return bool(out.out["hasConflicts"])

    assert not await disagree("1.2m", 1200000) and await disagree("1.2m", 1.2)
    assert await disagree("5m USD", "5m EUR") and await disagree("12m", 12000000, "number")
    # A field with no type of its own is money when one of the reads says so.
    read = {"value": 1200000, "type": "money"}
    assert not await disagree("1.2m", read, None) and await disagree("1.2m", 1200000, None)
