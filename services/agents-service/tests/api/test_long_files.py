"""Long files in a chat, by failure mode: the list of the chat's files naming one the person may not read, or counting
it; the list offered to an agent that reads no files; a reply that read a long file to its end still saying only part
of it was read. files-service and documents-service are their clients' fakes."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel.testing import ToolCall as Call
from ops_agent_kernel.types import AttachedFile
from ops_agents.api import chat_files
from ops_agents.api.auth import Principal
from ops_agents.api.chat_attachments import not_read_whole
from ops_agents.api.chat_files import ChatFiles
from ops_agents.api.child_runs import acting_for
from ops_agents.api.deps import Runtime
from ops_agents.graphs.common import CHAT_FILES_TOOL
from ops_agents.store.tenancy import tenant_scope
from ops_contracts.chat import ToolCall
from tests.api.test_chat import new_thread
from tests.api.test_chat_attachments import Rig, rig  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
from tests.api.test_chat_on_graph import stack  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
from tests.api.test_chat_workflow_runs import (  # noqa: F401
    AGENT,
    Lines,
    chat,
    hold,
    model,  # pyright: ignore[reportUnusedImport] - fixture
    say,
)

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
        ([{"start": 24, "text": "x" * 20}, {"start": 44, "text": "x" * 16}], False),
        ([{"text": "x" * 20}, {"start": 20, "text": "x" * 40}], False),
        ([{"start": 24, "text": "x" * 20}], True),
        ([{"start": 44, "text": "x" * 16}], True),
        ([{"fileId": "fil_2", "start": 24, "text": "x" * 36}], True),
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
