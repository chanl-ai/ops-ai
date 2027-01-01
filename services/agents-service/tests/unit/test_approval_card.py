"""An approval card filled from what the model sent: an input it left out (a hold's reason) shows as nothing, never as
the template's `{reason}`, and a row with nothing to show is left off the card."""

from __future__ import annotations

from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.tools import fill
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.store.reviews import DecisionOut
from ops_contracts.chat import ApprovalWidget, WidgetEvent
from tests.conftest import SEED


def test_a_placeholder_with_no_value_is_left_empty() -> None:
    assert fill("Hold {amount} for {reason}", {"amount": "3250"}) == "Hold 3250 for "


def test_a_hold_with_no_reason_shows_no_placeholder_and_no_empty_row() -> None:
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    payload = {"tool": "place_hold", "input": {"account_id": "CHQ-2219", "amount": 3250}, "review_id": "r1"}
    events = builder.apply("waiting_review", {"id": "i1", "payload": payload})
    card = next(e.widget for e in events if isinstance(e, WidgetEvent))
    assert isinstance(card, ApprovalWidget)
    shown = [card.title, card.summary, card.action, *(f.value for f in card.fields)]
    assert not any("{" in s for s in shown), shown
    assert all(f.value.strip() for f in card.fields), card.fields


def _held(decisions: dict[str, DecisionOut]) -> AssistantBuilder:
    """A reply whose model went straight to a reviewer-gated hold, as the chat reads it with `decisions` recorded."""
    builder = AssistantBuilder(
        load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"), decisions
    )
    args = {"account_id": "CHQ-2219", "amount": 3250}
    held = {"id": "c1", "tool": "place_hold", "server": "core-banking", "input": args, "status": "gated"}
    builder.apply("tool_call", held)
    payload = {
        "tool": "place_hold",
        "input": args,
        "review_id": "r1",
        "reviewers": "Fraud Operations",
        "action": "Hold",
    }
    builder.apply("waiting_review", {"id": "i1", "payload": payload})
    return builder


def test_a_held_call_reads_as_waiting_for_its_reviewer_until_decided() -> None:
    waiting = _held({}).message
    assert [c.status for c in waiting.tool_calls or []] == ["waiting"]
    said = "I drafted this for review: Hold 3250 on CHQ-2219. It waits for Fraud Operations to approve it."
    assert waiting.content == said
    decided = DecisionOut(
        thread_id="th_1", decision_id="d1", decision="approved", reason=None, decided_by="m.okafor",
        decided_at="t", review={}, attempts=1, run_id="run_2", resumed_at="t", step_up_ref=None, team_id="team_ops",
    )  # fmt: skip
    assert [c.status for c in _held({"i1": decided}).message.tool_calls or []] == ["success"]
