"""A knowledge base's answer settings applied to the turn's answer: an uncited answer from a base that withholds one
is replaced by the base's no-answer message, also when nothing is found; a cited answer, an answer from a file
attached in the turn, and a base that gives back pieces only, are left alone. The agent's own end check is off, as it
is for most agents."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import KNOWLEDGE_UNAVAILABLE, run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall
from ops_agent_kernel.types import (
    ATTACHMENT_KB,
    AgentSettings,
    AttachedFile,
    BaseAnswer,
    KnowledgeFound,
    Passage,
    PromptFragment,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
    TurnResult,
)
from ops_service_kit.http import Json
from tests.conftest import calls_in, model_on

FEES = Passage("doc_1", "Fee schedule", "Wires", "v2", "An outgoing wire costs 25.00.", "kb_fees")
MESSAGE = "I could not find that in the fee schedule. A banker will call you back."
WITHHOLDS = BaseAnswer("answer_with_citations", True, MESSAGE)
PIECES_ONLY = BaseAnswer("chunks", True, MESSAGE)
SETTINGS = AgentSettings("ag_fees", 1, [PromptFragment("You answer fee questions.")], "test-model", 6, 8)


class Tools:
    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        return ToolOutcome(True, {})


class Knowledge:
    def __init__(self, passages: list[Passage], answer: BaseAnswer) -> None:
        self.found = KnowledgeFound(passages, {"kb_fees": answer})

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return self.found


def writer(text: str) -> ModelEndpoint:
    return model_on(lambda messages, tools: text)


async def turn(answer: str, base: BaseAnswer, passages: list[Passage], attached: Sequence[Passage] = ()) -> TurnResult:
    files = [AttachedFile("fil_scan", "fees-scan.pdf")] if attached else []
    req = TurnRequest(
        "t1",
        "th1",
        SETTINGS,
        [],
        user_turn="What does a wire cost?",
        kb_ids=["kb_fees"],
        attachments=files,
        attached=list(attached),
    )
    ports = KernelPorts(model=writer(answer), tools=Tools(), knowledge=Knowledge(passages, base))
    events = [e async for e in run_turn(req, ports)]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return last.result


async def test_an_uncited_answer_from_a_withholding_base_is_replaced_by_its_message() -> None:
    result = await turn("A wire costs about 30.00, I think.", WITHHOLDS, [FEES])
    assert result.text == MESSAGE
    assert result.no_answer


async def test_a_cited_answer_from_a_withholding_base_is_kept() -> None:
    result = await turn("An outgoing wire costs 25.00 [1].", WITHHOLDS, [FEES])
    assert result.text == "An outgoing wire costs 25.00 [1]."


async def test_a_question_back_to_the_person_is_kept_but_an_uncited_claim_before_one_is_not() -> None:
    asked = "Which account is the wire from, and is it going abroad?"
    assert (await turn(asked, WITHHOLDS, [FEES])).text == asked
    assert (await turn("A wire costs about 30.00. Anything else?", WITHHOLDS, [FEES])).text == MESSAGE


async def test_facts_listed_on_lines_without_full_stops_before_a_question_are_withheld() -> None:
    """A list line ends without a full stop, so splitting on full stops leaves the lines and the closing question
    as one sentence that ends in "?": the question must not carry the uncited figures above it."""
    listed = "- Wire fee: 30.00\n- Card fee: 5.00\nWhich one do you need?"
    assert (await turn(listed, WITHHOLDS, [FEES])).text == MESSAGE


@pytest.mark.parametrize("said", ["A wire costs 30.00, does that help?", "Did you know a wire costs 30.00?"])
async def test_a_figure_stated_inside_a_question_is_withheld(said: str) -> None:
    assert (await turn(said, WITHHOLDS, [FEES])).text == MESSAGE


async def test_a_kept_question_back_is_not_a_no_answer_when_the_search_found_nothing() -> None:
    asked = "Which account is the wire from?"
    result = await turn(asked, WITHHOLDS, [])
    assert result.text == asked
    assert not result.no_answer


async def test_a_base_that_gives_back_pieces_only_never_withholds() -> None:
    result = await turn("A wire costs about 30.00, I think.", PIECES_ONLY, [FEES])
    assert result.text == "A wire costs about 30.00, I think."


async def test_nothing_found_says_the_bases_no_answer_message() -> None:
    result = await turn("Wires usually cost 30.00 at most banks.", WITHHOLDS, [])
    assert result.text == MESSAGE


async def test_an_answer_from_a_file_attached_in_the_turn_is_kept_when_the_bases_find_nothing() -> None:
    pages = [Passage("fil_scan", "fees-scan.pdf", "", "", f"Page {n} text.", ATTACHMENT_KB, n) for n in (1, 2)]
    result = await turn("2 pages.", WITHHOLDS, [], attached=pages)
    assert result.text == "2 pages."
    assert not result.no_answer


async def searched_for(agent_said: str, person_says: str, earlier: str = "What does a wire cost?") -> str:
    asked: list[str] = []

    class Recording(Knowledge):
        async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
            asked.append(query)
            return self.found

    req = TurnRequest(
        "t1",
        "th1",
        SETTINGS,
        [],
        transcript=[TranscriptMessage("user", earlier), TranscriptMessage("assistant", agent_said)],
        user_turn=person_says,
        kb_ids=["kb_fees"],
    )
    ports = KernelPorts(model=writer("About 25.00 [1]."), tools=Tools(), knowledge=Recording([FEES], WITHHOLDS))
    _ = [e async for e in run_turn(req, ports)]
    return asked[0]


async def test_an_answer_to_the_agents_question_searches_with_the_ask_it_answers_and_a_new_topic_alone() -> None:
    """A reply to the agent's own question ("Okafor, their annual review") names no topic the bases know, so the
    search also carries the person's earlier ask; after a full answer, a new question searches by itself."""
    answered = await searched_for("Which account is it from?", "The savings one.")
    assert "wire cost" in answered
    assert "savings" in answered
    assert await searched_for("A wire costs 25.00 [1].", "How do I close a card?") == "How do I close a card?"


async def test_the_earlier_ask_joined_into_the_search_is_capped_to_its_last_500_characters() -> None:
    """A long paste as the person's earlier message would crowd their answer out of the search text."""
    paste = "HEADMARK " + "filler line about fees. " * 100 + "the wire cost TAILMARK"
    says = "The savings one."
    query = await searched_for("Which account is it from?", says, earlier=paste)
    assert "HEADMARK" not in query
    assert "TAILMARK" in query
    assert says in query
    assert len(query) <= 500 + len(says) + 2


# A search_knowledge call the model makes during the turn, after the knowledge block, and the gateway's answer to it.
QUERY: Json = {"type": "object", "properties": {"query": {"type": "string"}}}
SEARCH = ToolGrant("search_knowledge", "kb", "Search knowledge", "read", QUERY)
WIRES = ToolGrant("find_wires", "core", "Find wires", "read", QUERY)
DOWN = {"error": "kb-service did not answer"}
FAILED = ToolOutcome(False, DOWN)
FOUND = ToolOutcome(
    True,
    {"passages": [{"text": "An outgoing wire costs 25.00.", "title": "Fee schedule", "itemId": "doc_1"}]},
)
NOTHING = ToolOutcome(True, {"passages": []})
ANSWERS_ONLY = BaseAnswer("answer_with_citations", False, MESSAGE)
UNCITED = "A wire costs about 30.00, I think."


class Gateway:
    """The tools port: each search_knowledge call gets the next of `searches` (the last repeats); find_wires returns a
    wire. Records every call that reached it."""

    def __init__(self, *searches: ToolOutcome) -> None:
        self.searches = list(searches)
        self.called: list[str] = []

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        self.called.append(tool)
        if tool == SEARCH.name:
            return self.searches.pop(0) if len(self.searches) > 1 else self.searches[0]
        return ToolOutcome(True, {"wires": [{"id": "wir_1", "fee": "25.00"}]})


def calling(tools: Sequence[str], then: str) -> ModelEndpoint:
    """A model that makes the calls `tools`, one a step, then answers `then`."""

    def script(messages: list[Json], offered: list[Json]) -> Answer:
        made = len(calls_in(messages))
        return Reply(tool_calls=[ToolCall(tools[made], {"query": "wire fee"})]) if made < len(tools) else then

    return model_on(script)


async def searched_turn(
    answer: str,
    base: BaseAnswer,
    gateway: Gateway,
    *,
    tools: Sequence[str] = (SEARCH.name,),
    block: Sequence[Passage] = (),
) -> TurnResult:
    req = TurnRequest("t1", "th1", SETTINGS, [SEARCH, WIRES], user_turn="What does a wire cost?", kb_ids=["kb_fees"])
    ports = KernelPorts(model=calling(tools, answer), tools=gateway, knowledge=Knowledge(list(block), base))
    events = [e async for e in run_turn(req, ports)]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    assert gateway.called == list(tools), "every call the model made reached the gateway"
    return last.result


def steps(result: TurnResult) -> list[tuple[str, str, object]]:
    return [(r.tool, r.status, r.output) for r in result.tool_calls]


async def test_a_failed_search_says_the_withholding_bases_message_and_the_step_shows_failed() -> None:
    result = await searched_turn(UNCITED, WITHHOLDS, Gateway(FAILED))
    assert result.text == MESSAGE
    assert result.no_answer
    assert steps(result) == [("search_knowledge", "error", DOWN)]


async def test_a_failed_search_from_a_base_that_does_not_withhold_says_the_bases_could_not_be_searched() -> None:
    result = await searched_turn(UNCITED, ANSWERS_ONLY, Gateway(FAILED))
    assert result.text == KNOWLEDGE_UNAVAILABLE


async def test_a_search_that_finds_nothing_says_the_withholding_bases_message() -> None:
    result = await searched_turn(UNCITED, WITHHOLDS, Gateway(NOTHING))
    assert result.text == MESSAGE


async def test_an_answer_from_another_systems_result_stands_after_a_failed_search() -> None:
    said = "Your last wire cost 25.00."
    result = await searched_turn(said, WITHHOLDS, Gateway(FAILED), tools=(SEARCH.name, WIRES.name))
    assert result.text == said


async def test_a_cited_answer_from_a_retried_search_stands_after_the_first_search_failed() -> None:
    said = "An outgoing wire costs 25.00 [1]."
    result = await searched_turn(said, WITHHOLDS, Gateway(FAILED, FOUND), tools=(SEARCH.name, SEARCH.name))
    assert result.text == said
    assert [c.n for c in result.citations] == [1]


async def test_an_answer_citing_the_knowledge_block_stands_after_a_failed_search() -> None:
    said = "An outgoing wire costs 25.00 [1]."
    result = await searched_turn(said, ANSWERS_ONLY, Gateway(FAILED), block=[FEES])
    assert result.text == said


async def test_an_uncited_answer_from_the_knowledge_block_stands_after_a_failed_search() -> None:
    """The block brought a passage, so the knowledge service answered this turn; a later search that failed does not
    make it unavailable. No base withholds here: the answer is kept, is not a no-answer, and the step shows failed."""
    result = await searched_turn(UNCITED, ANSWERS_ONLY, Gateway(FAILED), block=[FEES])
    assert result.text == UNCITED
    assert not result.no_answer
    assert steps(result) == [("search_knowledge", "error", DOWN)]


@pytest.mark.parametrize("base", [ANSWERS_ONLY, WITHHOLDS], ids=["base_does_not_withhold", "base_withholds"])
async def test_a_question_back_to_the_person_is_kept_after_a_failed_search(base: BaseAnswer) -> None:
    """Nothing to cite in a question, so the unavailable line (said through the same rule as a base's message) and a
    withholding base's own message both leave it alone."""
    asked = "Which account is the wire from?"
    result = await searched_turn(asked, base, Gateway(FAILED))
    assert result.text == asked
    assert not result.no_answer
