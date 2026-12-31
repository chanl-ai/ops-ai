"""How a turn numbers the passages of earlier replies beside its own, by failure mode: an old source number names
another passage of this turn; earlier passages take every number this turn's search needs. That a chat sends its
earlier calls and passages at all is in tests/api/test_follow_up_message.py."""

from __future__ import annotations

from typing import cast

import pytest

from ops_agent_kernel.ports import KernelPorts
from ops_agent_kernel.testing import Answer, Reply, Script, ToolCall
from ops_agent_kernel.types import Passage, PastCall, PastSource, TranscriptMessage, TurnRequest
from ops_service_kit.http import Json
from tests.conftest import model_on, returned
from tests.unit.test_kernel import HOLDS, LIMITS, SEARCH, SETTINGS, FixedKnowledge, SearchingTools, run

SEARCHED = "search_knowledge"


def found_by_a_call(*passages: Passage) -> PastCall:
    """An earlier search with what it returned, as tools-service answers one."""
    kept = [{"itemId": p.document_id, "title": p.title, "section": p.section, "text": p.text} for p in passages]
    return PastCall(SEARCHED, {"query": "wire"}, {"passages": kept})


def after(reply: TranscriptMessage, ask: str) -> TurnRequest:
    """A turn that asks `ask` after `reply`, on an agent that can search."""
    said = [TranscriptMessage("user", "What is the wire limit?"), reply]
    return TurnRequest("t2", "th1", SETTINGS, [SEARCH], transcript=said, user_turn=ask, kb_ids=["kb_people"])


def ports(script: Script, *found: Passage) -> KernelPorts:
    return KernelPorts(model=model_on(script), tools=SearchingTools(), knowledge=FixedKnowledge([*found]))


def said_by(request: list[Json], role: str) -> list[str]:
    """The text of each message of `role`, oldest first."""
    contents = [m["content"] for m in request if m.get("role") == role and m.get("content")]
    return [c if isinstance(c, str) else "".join(str(p["text"]) for p in cast(list[Json], c)) for c in contents]


async def test_an_answer_from_the_earlier_search_cites_it_beside_this_turns_own_passages() -> None:
    requests: list[list[Json]] = []

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        requests.append(messages)
        [earlier] = returned(messages, every=True)
        return f"As I said, $25,000 a day [{earlier['passages'][0]['n']}]."

    reply = TranscriptMessage(
        "assistant",
        "It is $25,000 [1].",
        (found_by_a_call(LIMITS),),
        (PastSource(1, LIMITS.document_id, LIMITS.text),),
    )
    _, result = await run(after(reply, "And per day?"), ports(script, HOLDS))
    assert result.text == "As I said, $25,000 a day [2].", result.text
    assert [(c.n, c.passage.document_id) for c in result.citations] == [(2, LIMITS.document_id)], result.citations
    assert said_by(requests[0], "assistant") == ["It is $25,000 [2]."], "[1] is this turn's own passage"


@pytest.mark.parametrize("found", ["by a call", "beside the question"])
async def test_a_search_after_a_long_one_is_still_numbered_so_it_can_be_cited(found: str) -> None:
    rules = [Passage(f"doc_{n}", "", "", "", f"p{n}", "kb_people") for n in range(1, 100)]
    listed = "Here " + "".join(f"[{n}]" for n in range(1, 100)) + "."
    sources = tuple(PastSource(n, p.document_id, p.text, p) for n, p in enumerate(rules, 1))
    earlier = {
        "by a call": TranscriptMessage("assistant", "Here.", (found_by_a_call(*rules),)),
        "beside the question": TranscriptMessage("assistant", listed, sources=sources),
    }[found]

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if messages[-1].get("role") != "tool":
            return Reply(tool_calls=[ToolCall(SEARCHED, {"query": "wire limits"})])
        [new] = returned(messages)
        return f"It is $25,000 [{new['passages'][0]['n']}]."

    _, result = await run(after(earlier, "What is the wire limit?"), ports(script))
    assert [c.passage.document_id for c in result.citations] == ["itm_limits"], result
