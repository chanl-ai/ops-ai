"""Long files in a chat, by failure mode: the list of the chat's files naming one the person may not read, or counting
it; the list offered to an agent that reads no files; a reply that read a long file to its end still saying only part
of it was read, or how far it read counted in its answers' masked text; a reply ending at 120 seconds whatever the
setting says, or ending at the limit without saying so. files-service and documents-service are their clients'
fakes."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel import pii
from ops_agent_kernel.testing import ToolCall as Call
from ops_agent_kernel.types import AttachedFile, TurnRequest, TurnResult
from ops_agents.api import chat_files
from ops_agents.api.auth import Principal
from ops_agents.api.chat_attachments import not_read_whole
from ops_agents.api.chat_files import ChatFiles
from ops_agents.api.child_runs import acting_for
from ops_agents.api.deps import Runtime
from ops_agents.graphs import agent_wrapper
from ops_agents.graphs.common import CHAT_FILES_TOOL, kernel_turn
from ops_agents.store.tenancy import tenant_scope
from ops_contracts.chat import ToolCall
from ops_service_kit.settings import Settings
from tests.api.test_chat import new_thread
from tests.api.test_chat_attachments import Rig, rig  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
from tests.api.test_chat_on_graph import stack  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
from tests.api.test_chat_workflow_runs import (  # noqa: F401
    AGENT,
    WRITE,
    Lines,
    card,
    chat,
    hold,
    model,  # pyright: ignore[reportUnusedImport] - fixture
    say,
)
from tests.conftest import SEED, FakeGraphModels, empty_engine, started

PAGES = ["First page.", "Last page: the parties settle at 4,317.20."]


def _person(role: str, *, key: bool = False) -> Principal:
    return Principal(
        name=role, email="" if key else f"{role}@harborpine.example", team_id="team_ops", tenant_id="local",
        team_ids=("team_ops",), sub=f"sub_{role}", is_key=key, role=role, roles={"team_ops": role},
    )  # fmt: skip


@pytest.mark.parametrize(
    ("person", "names"),
    [
        (_person("builder"), ["paper.pdf", "staff-rates.pdf"]),
        (_person("chat_user"), ["paper.pdf"]),
        (_person("chat_user", key=True), ["paper.pdf"]),
    ],
    ids=["may read knowledge", "may not", "an API key that may not"],
)
async def test_the_list_holds_only_the_files_the_person_may_read_and_says_nothing_of_others(
    person: Principal,
    names: list[str],
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
    rig: Rig,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, rt = stack
    tid = (await new_thread(client))["id"]
    team = await rig.team(tid)
    paper = await rig.put(team, "paper.pdf", PAGES)
    rates = await rig.put(team, "staff-rates.pdf", PAGES, purpose="knowledge_source")
    theirs = await rig.put("team_elsewhere", "theirs.pdf", PAGES)
    attached: list[Any] = [{"fileId": f["fileId"], "name": f["name"]} for f in (paper, rates, theirs)]
    monkeypatch.setattr(chat_files, "get_config", lambda: {"configurable": {"thread_id": tid}})
    with tenant_scope("local"), acting_for(person):
        listed = await ChatFiles(rt).run(attached)
    by_name = {"paper.pdf": paper, "staff-rates.pdf": rates}
    assert listed.ok and listed.output == {
        "files": [
            {
                "fileId": by_name[n]["fileId"],
                "name": n,
                "type": "application/pdf",
                "characters": len("\n\n".join(PAGES)),
            }
            for n in names
        ]
    }, listed.output


async def test_an_agent_that_reads_files_can_list_the_chats_and_no_other_agent_is_offered_the_list(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
    rig: Rig,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    client, rt = stack
    tid = await chat(client)
    paper = await rig.put(await rig.team(tid), "paper.pdf", PAGES)
    model.then("Noted.")
    await say(client, tid, "Here is a paper.", attachments=[paper])
    assert CHAT_FILES_TOOL not in model.sent[0][1], "this agent holds no read_file"
    hold(rt, AGENT, "read_file")
    model.then([Call(CHAT_FILES_TOOL, {})], "One file.")
    events = await say(client, tid, "Which files are here?")
    assert CHAT_FILES_TOOL in model.sent[0][1]
    [call] = [c for c in events[-1]["message"]["toolCalls"] if c["name"] == CHAT_FILES_TOOL]
    assert [f["name"] for f in call["output"]["files"]] == ["paper.pdf"], call


def _read(output: dict[str, Any], tool: str = "read_file") -> ToolCall:
    return ToolCall(id="c1", name=tool, server="tools", input={}, output=output, status="success", duration_ms=1)


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ([{"start": 24, "end": 44}, {"start": 44, "end": 60}], False),
        ([{"start": 0, "end": 20}, {"start": 20, "end": 60}], False),
        ([{"start": 24, "end": 44}], True),
        ([{"start": 44, "end": 60}], True),
        ([{"fileId": "fil_2", "start": 24, "end": 60}], True),
        ([], True),
    ],
    ids=["read on to the end", "from the top", "stopped before the end", "a gap", "another file", "nothing read"],
)
def test_a_reply_says_only_part_was_read_until_it_read_the_file_to_its_end(
    answers: list[dict[str, Any]], said: bool
) -> None:
    cut = [AttachedFile("fil_1", "paper.pdf", shown=24, length=60)]
    notes = not_read_whole(cut, [_read({"fileId": "fil_1", **a}) for a in answers])
    assert bool(notes) is said and all("Only part of paper.pdf was read" in n for n in notes), notes


PAPER = "The minutes name k.addo@harborpine.example and a@b.co as members, and end here."
LONG_NAME, SHORT_NAME = PAPER.index("k.addo"), PAPER.index("a@b.co")


@pytest.mark.parametrize(
    ("shown", "parts", "said"),
    [
        (LONG_NAME, [(LONG_NAME, len(PAPER))], False),
        (SHORT_NAME, [(SHORT_NAME, SHORT_NAME + 6), (SHORT_NAME + 7, len(PAPER))], True),
    ],
    ids=["read to its end, its masked text shorter", "a gap that a longer masked text would cover"],
)
def test_how_far_a_reply_read_is_counted_in_the_papers_own_characters_when_its_answers_are_masked(
    shown: int, parts: list[tuple[int, int]], said: bool
) -> None:
    cut = [AttachedFile("fil_1", "paper.pdf", shown=shown, length=len(PAPER))]
    answers = [
        pii.masked({"fileId": "fil_1", "text": PAPER[b:e], "start": b, "end": e, "left": len(PAPER) - e})
        for b, e in parts
    ]
    assert all("@" not in a["text"] for a in answers), answers
    assert bool(not_read_whole(cut, [_read(a) for a in answers])) is said, answers


@asynccontextmanager
async def _limited(database_url: str, seconds: float) -> AsyncGenerator[tuple[AsyncClient, Runtime]]:
    """The service with OPS_TURN_DEADLINE_SECONDS set to `seconds`."""
    settings = Settings(database_url=database_url, seed_dir=SEED, turn_deadline_seconds=seconds)
    async with empty_engine(database_url) as engine, started(engine, settings, FakeGraphModels()) as (app, c):
        yield c, app.state.runtime


async def test_a_reply_and_the_one_that_goes_on_after_an_approval_have_the_time_the_setting_gives(
    database_url: str,
    model: Lines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: dict[str, float] = {}

    async def seen(node: str, req: TurnRequest, *rest: Any) -> TurnResult:
        given[node] = req.deadline_seconds
        return await kernel_turn(node, req, *rest)

    monkeypatch.setattr(agent_wrapper, "kernel_turn", seen)
    async with _limited(database_url, 200) as (c, _):
        tid = await chat(c)
        model.then([WRITE], "Asked for it.")
        url, _ = card(await say(c, tid, "Ask for the document."), "approval")
        decided = await c.post(f"/chat/threads/{tid}{url}", json={"type": "approve"})
        assert decided.status_code == 200, decided.text
    assert given == {"agent": 200, "resume": 200}


async def test_a_reply_that_reaches_the_limit_ends_there_and_says_so_on_the_stream_and_when_reloaded(
    database_url: str,
) -> None:
    async with _limited(database_url, 1) as (c, _):
        tid = await chat(c)
        events = await say(c, tid, "Say hello (hold 5 seconds)")
        said = "The reply took longer than 1 seconds and was stopped."
        assert events[-1]["type"] == "error" and events[-1]["message"] == said, events[-1]
        saved = (await c.get(f"/chat/threads/{tid}")).json()["data"]["messages"][-1]
        assert saved["error"] == said, saved
