"""What the model is told of the turn's own knowledge search, by failure mode: weak passages handed over with no word
that none of them answers; that said of a search which ran only in part; and either said of passages that do answer.
kb-service is faked at its search route, so its reply is read by KbService and reaches the model through the turn."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import last_user_text
from ops_agent_kernel.types import AgentSettings, PromptFragment, TurnRequest
from ops_agents.activities.knowledge import KbService
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.http import Json
from tests.conftest import model_on

ASK = "What does a wire cost?"
NOTHING, PARTIAL = "Nothing in the knowledge bases answers", "did not run"
SKIPPED = [{"lane": "meaning", "reason": "embedding_unavailable: provider_unavailable"}]


class NoTools:
    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        raise AssertionError(f"the turn calls no tool, and it called {tool}")


async def prompt_after(no_answer: bool, skipped: list[dict[str, str]]) -> str:
    """The turn's message to the model when kb-service answers its search so."""
    passage = {"itemId": "doc_1", "title": "Fee schedule", "section": "Wires", "version": "v2", "kbId": "kb_fees"}
    ran = ["keyword"] if skipped else ["keyword", "meaning"]
    found: dict[str, Any] = {
        "passages": [{**passage, "text": "Wires are sent the same day."}],
        "noAnswer": no_answer,
        "lanes": {"asked": ["keyword", "meaning"], "ran": ran, "skipped": skipped},
    }

    def kb_service(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/knowledge-bases/search", request.url
        return httpx.Response(200, json={"success": True, "data": found})

    sent: list[str] = []

    def script(messages: list[Json], tools: list[Json]) -> str:
        sent.append(last_user_text(messages))
        return "I do not know."

    settings = AgentSettings("ag_fees", 1, [PromptFragment("You answer fee questions.")], "test-model", 6, 8)
    req = TurnRequest("t1", "th1", settings, [], user_turn=ASK, kb_ids=["kb_fees"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(kb_service), base_url="http://kb") as http:
        kb = ServiceClient(http, dev_service_signer(), "agents", "kb", ["knowledge:view"], tenant=lambda: "t_bank")
        ports = KernelPorts(model=model_on(script), tools=NoTools(), knowledge=KbService(kb))
        events = [e async for e in run_turn(req, ports)]
    assert isinstance(events[-1], TurnFinished) and len(sent) == 1, events
    return sent[0]


@pytest.mark.parametrize(
    ("no_answer", "skipped", "says"),
    [(True, [], NOTHING), (True, SKIPPED, PARTIAL), (False, SKIPPED, None)],
    ids=["nothing_answers", "nothing_answers_in_a_partial_search", "a_passage_answers"],
)
async def test_the_model_is_told_after_the_passages_when_none_of_them_answers(
    no_answer: bool, skipped: list[dict[str, str]], says: str | None
) -> None:
    prompt = await prompt_after(no_answer, skipped)
    block, closing, after = prompt.partition("</knowledge>")
    assert "Wires are sent the same day." in block and closing and ASK in after, prompt
    assert [words for words in (NOTHING, PARTIAL) if words in prompt] == ([says] if says else []), prompt
    assert says is None or says in after, prompt
