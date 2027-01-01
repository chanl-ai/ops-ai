"""The end-clean check: a finished answer with an error code, a stray last word, an offer to try again after lookups
that all failed, or uncited knowledge gets one correction call naming the defect.

One test per way it breaks: a code reaches the person (F4); the correction loops (F5); an id or a capitalised word is
taken for a code (F6), or an ordinary word for a tool's name, and the answer is written again; a stray "ok" stays; an
offer to read again after failed reads stays, or a question only the person can answer is reworded or cut; knowledge
used without a citation stays, also in a turn that wrote, or a tool answer or a short confirmation is forced to
cite."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from ops_agent_kernel import answer_check
from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import KernelEvent, TextReplaced, TurnFinished
from ops_agent_kernel.kernel import _replace, run_turn  # pyright: ignore[reportPrivateUsage]
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall
from ops_agent_kernel.types import (
    AgentSettings,
    DataBlock,
    Passage,
    PastCall,
    PromptFragment,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
    TurnResult,
)
from ops_service_kit.http import Json
from tests.conftest import asked, calls_in, model_on

CASES = ToolGrant(
    "find_cases", "ops", "Find cases", "read", {"type": "object", "properties": {"search": {"type": "string"}}}
)
LOOKUP = ToolGrant("lookup", "bank", "Look up an account", "read", {"type": "object", "properties": {}})
POLICY = Passage("doc_1", "Credit policy", "4 Documents", "v1", "Two years of tax returns are required.", "kb_risk")
SETTINGS = AgentSettings("ag_ops", 1, [PromptFragment("You are Ops Assistant.")], "test-model", 6, 8, end_check=True)


class Tools:
    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        return ToolOutcome(True, {"cards": [], "summary": "2 case(s) match"})


class Knowledge:
    def __init__(self, passages: list[Passage]) -> None:
        self.passages = passages

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return self.passages


class Writer:
    """Answers the person's turn with `first` (after one find_cases when `read`), and a correction prompt with
    `fixed`; counts the model calls."""

    def __init__(self, first: str, fixed: str, *, read: bool = False) -> None:
        self.first, self.fixed, self.read = first, fixed, read
        self.read_tool = "find_cases"
        self.calls = 0
        self.corrections: list[str] = []
        self.offered: list[list[Json]] = []

    def _reply(self, messages: list[Json]) -> str | tuple[str, dict[str, Any]]:
        self.calls += 1
        prompt = asked(messages)
        if prompt.startswith("Your reply "):
            self.corrections.append(prompt)
            return self.fixed
        called = bool(calls_in(messages))
        return (
            (self.read_tool, {"search": "open"} if self.read_tool == "find_cases" else {"query": "overdue"})
            if self.read and not called
            else self.first
        )

    def model(self) -> ModelEndpoint:
        def script(messages: list[Json], tools: list[Json]) -> Answer:
            self.offered.append(tools)
            out = self._reply(messages)
            return out if isinstance(out, str) else Reply(tool_calls=[ToolCall(*out)])

        return model_on(script)


async def run(
    writer: Writer,
    *,
    tools: list[ToolGrant],
    passages: list[Passage] | None = None,
    tool_answers: Tools | None = None,
    **given: Any,
) -> tuple[list[KernelEvent], TurnResult]:
    given = {"user_turn": "What needs me?", "kb_ids": ["kb_risk"] if passages else [], **given}
    req = TurnRequest("t1", "th1", SETTINGS, tools, **given)
    ports = KernelPorts(model=writer.model(), tools=tool_answers or Tools(), knowledge=Knowledge(passages or []))
    events = [e async for e in run_turn(req, ports)]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return events, last.result


async def test_an_error_code_is_corrected_once_into_words() -> None:
    # F4: the code reached the person as "Error: CONNECTION_NOT_LINKED — Salesforce needs ...".
    writer = Writer("Error: CONNECTION_NOT_LINKED. Salesforce needs your sign-in.", "Salesforce needs your sign-in.")
    events, result = await run(writer, tools=[])
    assert result.text == "Salesforce needs your sign-in."
    assert any(isinstance(e, TextReplaced) and e.text == result.text for e in events)
    assert writer.calls == 2 and "CONNECTION_NOT_LINKED" in writer.corrections[0]


async def test_a_reworded_answer_is_not_recorded_as_text_a_guardrail_took_back() -> None:
    # Ordinary replies showed "what the guardrail took back" when the end check only reworded them.
    writer = Writer("Two cases are open for you.\n\nok", "Two cases are open for you.")
    events, result = await run(writer, tools=[])
    assert any(isinstance(e, TextReplaced) for e in events), "the reworded answer replaces what streamed"
    assert (result.retracted, result.withheld) == (None, None), result


def test_sending_the_text_already_on_screen_records_nothing_taken_back() -> None:
    state = SimpleNamespace(text="Two cases are open.", shown_text="Two cases are open.", retracted="")
    for guardrail in (False, True):
        _replace(cast(Any, state), "Two cases are open.", guardrail=guardrail)
        assert state.retracted == "", guardrail


async def test_a_correction_that_repeats_the_defect_is_not_retried() -> None:
    # F5: one correction at most; one that still carries the code leaves the answer as it was.
    writer = Writer("RATE_LIMITED, try later.", "RATE_LIMITED again.")
    _, result = await run(writer, tools=[])
    assert writer.calls == 2
    assert result.text == "RATE_LIMITED, try later."


async def test_an_answer_in_plain_words_is_written_once() -> None:
    # F6: a record id or a notice's own title is not a code.
    said = "Customer CUS-1002 has a NOTICE OF LEVY, case SYN-2026-0006 [1]."
    writer = Writer(said, "unused")
    _, result = await run(writer, tools=[LOOKUP])
    assert (writer.calls, result.text) == (1, said), writer.corrections


async def test_a_record_id_or_tool_name_in_the_reply_is_corrected() -> None:
    # A live reply read "the annual review at 2:00 pm (case_0eef29f68716) ... (my_human_tasks)".
    writer = Writer("The review is at 2:00 pm (case_0eef29f68716).", "The Okafor review is at 2:00 pm.", read=True)
    _, result = await run(writer, tools=[CASES])
    assert writer.calls == 3 and result.text == "The Okafor review is at 2:00 pm."
    tools = frozenset({"find_cases", "lookup", "plan", "place_wire_hold", "present", "form1040"})
    shown = {
        "Nothing waits for you (find_cases).": "find_cases",
        "I used place_wire_hold for it.": "place_wire_hold",
        "The table comes from `present`.": "present",
        "I called plan(title) first.": "plan",
        "I used form1040 for the figures.": "form1040",
        "Your plan: be present for the lookup (Friday). The plan (two steps) and its plan(s) follow.": None,
    }
    assert {text: answer_check.internal_name(text, tools) for text in shown} == shown


async def test_a_stray_ok_at_the_end_is_corrected() -> None:
    writer = Writer("Two cases are open for you.\n\nok", "Two cases are open for you.")
    _, result = await run(writer, tools=[])
    assert writer.calls == 2 and result.text == "Two cases are open for you."


async def test_a_sentence_that_ends_in_done_is_not_stray() -> None:
    # "...until the review is done." was taken for a stray "done" and corrected away.
    writer = Writer("The control counts as not tested until the review is done.", "unused")
    _, result = await run(writer, tools=[])
    assert writer.calls == 1 and result.text.endswith("is done.")


class Failing(Tools):
    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        return ToolOutcome(False, {"error": "The team has no file named open."})


async def test_an_offer_to_read_more_after_failed_reads_is_corrected() -> None:
    # A live reply after three failed reads: "I can retry now using the platform's defaults ... proceed?"
    writer = Writer(
        "The reads failed; I can retry with your own open cases. Proceed?", "Nothing could be read.", read=True
    )
    req = TurnRequest("t1", "th1", SETTINGS, [CASES], user_turn="What needs me?")
    events = [
        e async for e in run_turn(req, KernelPorts(model=writer.model(), tools=Failing(), knowledge=Knowledge([])))
    ]
    result = events[-1]
    assert isinstance(result, TurnFinished)
    assert writer.calls == 3 and result.result.text == "Nothing could be read.", result.result.text


@pytest.mark.parametrize(
    ("said", "tools"),
    [
        ("Would you like me to place the hold for 24 or 72 hours?", None),
        ("I could not find that wire. Which account would you like me to look in?", Failing()),
        ("Acme has two open wires, both for Friday. I could not find a third one.", Tools()),
    ],
    ids=["a question, no lookup", "a question after a lookup that failed", "an answer that names what is missing"],
)
async def test_a_clean_answer_reaches_the_person_whole(said: str, tools: Tools | None) -> None:
    writer = Writer(said, "unused", read=tools is not None)
    _, result = await run(writer, tools=[CASES], tool_answers=tools)
    assert writer.corrections == [] and result.text == said, (writer.corrections, result.text)


async def test_knowledge_used_without_a_citation_is_corrected() -> None:
    writer = Writer("Two years of tax returns are required.", "Two years of tax returns are required [1].")
    _, result = await run(writer, tools=[], passages=[POLICY])
    assert writer.calls == 2 and [c.n for c in result.citations] == [1]


async def test_a_correction_that_drops_the_answer_keeps_the_answer() -> None:
    # A reply about what the assistant can do had no citation; the correction rewrote it as "nothing found [1]".
    first = (
        "I can't create a knowledge base from chat. Open Knowledge, choose New knowledge base, and add this file "
        "from Files so later chats can search it."
    )
    writer = Writer(first, "I couldn't find that in the passages [1].")
    _, result = await run(writer, tools=[], passages=[POLICY])
    assert writer.calls == 2 and result.text == first


async def test_a_tool_answer_in_a_knowledge_thread_is_not_forced_to_cite() -> None:
    writer = Writer("Two cases match.", "unused", read=True)
    _, result = await run(writer, tools=[CASES], passages=[POLICY])
    assert writer.calls == 2 and result.text == "Two cases match."


EDIT = ToolGrant(
    "edit_document",
    "files",
    "Edit",
    "write",
    {"type": "object", "properties": {}},
    requires_approval=False,
    opens_beside=True,
)
TERMS = Passage(
    "doc_2",
    "Lending terms",
    "2 Conditions",
    "v1",
    "Equipment is insured for its full replacement cost. Statements are due within 120 days. "
    "Holds last 24 hours. A fee is $3,000.",
    "kb_risk",
)


class Filing(Writer):
    """Calls each of `names` in turn, then answers as a Writer does; `made` holds the calls that reached a system."""

    def __init__(self, first: str, fixed: str, *names: str) -> None:
        super().__init__(first, fixed)
        self.names = names
        self.made: list[str] = []

    def _reply(self, messages: list[Json]) -> str | tuple[str, dict[str, Any]]:
        out = super()._reply(messages)
        return (self.names[len(self.made)], {}) if len(self.made) < len(self.names) else out

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.made.append(tool)
        return ToolOutcome(True, {"revision": 8})


FACTS = "I added both conditions: insured at full replacement cost, and statements within 120 days."


async def test_knowledge_used_in_a_turn_that_wrote_is_cited_and_the_write_is_made_once() -> None:
    writer = Filing(FACTS, f"{FACTS[:-1]} [1].", "edit_document")
    _, result = await run(writer, tools=[EDIT], passages=[TERMS], tool_answers=cast(Any, writer))
    assert [c.n for c in result.citations] == [1], result.text
    assert writer.made == ["edit_document"] and len(writer.corrections) == 1
    # The correction is offered no tool, so it cannot make the write again.
    assert writer.offered[0] and writer.offered[-1] == []


@pytest.mark.parametrize("access", ["read", "workflow"])
async def test_a_write_beside_a_read_is_not_forced_to_cite(access: Any) -> None:
    # What the read returned may be where the facts come from.
    other = ToolGrant("lookup", "bank", "Look up", access, {"type": "object", "properties": {}}, opens_beside=True)
    writer = Filing(FACTS, "unused", "lookup", "edit_document")
    _, result = await run(writer, tools=[EDIT, other], passages=[TERMS], tool_answers=cast(Any, writer))
    assert writer.made == ["lookup", "edit_document"]
    assert writer.corrections == [] and result.text == FACTS


RATES = [
    TranscriptMessage("user", "When is it due?"),
    TranscriptMessage("assistant", "In 120 days.", (PastCall("lookup", {}, {"dueInDays": 120, "fee": 3000}),)),
]


@pytest.mark.parametrize(
    ("first", "given"),
    [
        ("Added to the conditions.", {}),
        ("The hold is placed for 24 hours.", {"user_turn": "Hold it for 24 hours."}),
        ("I set the $3,000 to 120 days.", {"transcript": RATES}),
        ("Full replacement cost moved up.", {"data": DataBlock("items", "", "", ["Full replacement cost"])}),
    ],
    ids=["no fact", "the person said it", "an earlier read returned it", "the open document says it"],
)
async def test_a_confirmation_that_tells_nothing_from_a_passage_gets_no_source(first: str, given: Json) -> None:
    writer = Filing(first, f"{first} [1]", "edit_document")
    _, result = await run(writer, tools=[EDIT], passages=[TERMS], tool_answers=cast(Any, writer), **given)
    assert writer.made == ["edit_document"] and writer.corrections == []
    assert (result.text, result.citations) == (first, [])


def test_the_check_reads_codes_only_in_capitals() -> None:
    assert answer_check.error_code("call find_cases with search_knowledge") is None
    assert answer_check.error_code('{"error": "FORBIDDEN"}') == "FORBIDDEN"
    assert answer_check.error_code("Error: Unknown file") is None


SEARCH = ToolGrant(
    "search_knowledge", "kb", "Search", "read", {"type": "object", "properties": {"query": {"type": "string"}}}
)


class Searching(Tools):
    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        passage = {
            "text": "Overdue reviews escalate after 10 business days.",
            "title": "Control testing",
            "itemId": "itm_1",
        }
        return ToolOutcome(True, {"passages": [passage]})


async def searched(first: str, fixed: str) -> tuple[Writer, TurnResult]:
    writer = Writer(first, fixed, read=True)
    writer.read_tool = "search_knowledge"
    # An agent that may search every base of its team (as the Ops Assistant does), so the call reaches the tool.
    req = TurnRequest(
        "t1",
        "th1",
        SETTINGS,
        [SEARCH],
        user_turn="What does our policy say about overdue reviews?",
        all_team_knowledge=True,
    )
    events = [
        e async for e in run_turn(req, KernelPorts(model=writer.model(), tools=Searching(), knowledge=Knowledge([])))
    ]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return writer, last.result


async def test_a_searched_passage_cited_by_number_becomes_a_citation() -> None:
    # A policy answer ended "from 'Control testing and exceptions.'": a search's passages had no number to cite.
    writer, result = await searched("Overdue reviews escalate after 10 business days [1].", "unused")
    assert writer.calls == 2, writer.corrections
    assert [(c.n, c.passage.title, c.passage.document_id) for c in result.citations] == [
        (1, "Control testing", "itm_1")
    ]


async def test_an_answer_from_searched_passages_without_a_citation_is_corrected() -> None:
    writer, result = await searched(
        "Overdue reviews escalate after 10 business days.", "They escalate after 10 days [1]."
    )
    assert writer.calls == 3 and [c.n for c in result.citations] == [1], writer.corrections


async def test_an_interview_question_with_its_quick_replies_is_left_alone() -> None:
    # Logging a meeting must ask "update the open opportunity or open a new one?" after reading it; the check took
    # that for an offer to read more and rewrote it into a statement.
    class Interviewer(Writer):
        def _reply(self, messages: list[Json]) -> str | tuple[str, dict[str, Any]]:
            out = super()._reply(messages)
            presented = any(name == "present" for name, _ in calls_in(messages))
            if isinstance(out, str) and out == self.first and not presented:
                return ("present", {"followUps": ["Update Education savings", "Open a new opportunity"]})
            return out

    writer = Interviewer("Update Education savings, or open a new opportunity?", "unused", read=True)
    _, result = await run(writer, tools=[CASES])
    assert writer.corrections == [] and result.text.endswith("?"), (writer.corrections, result.text)
