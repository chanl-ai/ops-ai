"""Who sees a task's personal data, through the real routes with the tokens platform-service mints, by failure mode:
someone who may open a task but not decide it reads the customer's SSN and account id in its fields and details; whoever
holds the decide cell in the task's team sees them masked and cannot check what they approve. The cell is
`reviews.decide` (an Approver's, a Builder's and an Admin's by default); a Viewer opens tasks and holds none."""

from __future__ import annotations

import json
from typing import cast

import pytest
from httpx import AsyncClient, Response

from ops_service_kit.http import Json, JsonList, JsonValue
from tests.api.test_action_roles import KEY, REVIEWER
from tests.api.test_case_page import _waiting_with, data, typed_case  # pyright: ignore[reportPrivateUsage]
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_write_approval_policy import (
    dev_platform,  # noqa: F401  # pyright: ignore[reportUnusedImport] - a fixture
    person,
)
from tests.conftest import sse_events
from tests.engine.test_lifecycle_rights import VIEWER

ASK = (
    'call request_document {"customerId": "C-1042", "accountId": "BUS-7781", "document": "proof of address",'
    ' "reason": "SSN 123-45-6789 on file"}'
)
REAL = ("BUS-7781", "123-45-6789")


def _shown(name: str, r: Response) -> str:
    """What a read shows of the task. A conversation's run is James's own reply, so his message and the call it typed
    are his; the task's values reach him only through the approval card, which must show them masked."""
    if not name.startswith("run "):
        return r.text
    frames = sse_events(r.text)
    cards: JsonList = [e["data"]["widget"] for e in frames if e.get("event") == "chat.widget"]
    for e in frames:
        if e.get("event") == "chat.done":
            cards += cast(JsonList, e["data"]["message"].get("widgets") or [])
    assert cards, f"{name} carries no approval card"
    return json.dumps(cards)


async def _task(c: AsyncClient) -> tuple[str, str]:
    """A write James, a Viewer, asked for in chat, waiting for a person in team_ops: its id and its approval URL."""
    james = person("usr_james", ["team_ops"], role="viewer")
    thread = (await c.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=james)).json()["data"]
    sent = await c.post(
        f"/chat/threads/{thread['id']}/messages",
        json={"content": ASK},
        headers={**james, "Accept": "text/event-stream"},
    )
    assert sent.status_code == 200, sent.text
    events = sse_events(sent.text)
    widget = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"
    return str(thread["id"]), url


@pytest.mark.parametrize(("role", "decides"), [("viewer", False), ("approver", True), ("admin", True)])
async def test_only_who_may_decide_a_task_sees_its_real_values(
    dev_platform: AsyncClient,  # noqa: F811
    role: str,
    decides: bool,
) -> None:
    c = dev_platform
    task, _ = await _task(c)
    reader = person(f"usr_{role}", ["team_ops"], role=role)
    one = await c.get(f"/reviews/{task}", headers=reader)
    listed = await c.get("/reviews", headers=reader)
    assert one.status_code == 200 and listed.status_code == 200, (one.text, listed.text)
    rows = [r for r in listed.json()["data"]["data"] if r["id"] == one.json()["data"]["id"]]
    assert rows, listed.text
    for shown in (json.dumps(one.json()["data"]), json.dumps(rows)):
        if decides:
            assert all(v in shown for v in REAL), shown
        else:
            assert not any(v in shown for v in REAL) and "[account]" in shown and "[SSN]" in shown, shown
            # What names the task stays readable: its id, its customer's id and its deciding team.
            assert task in shown and "C-1042" in shown and "team_ops" in shown, shown


# An Extract from file result whose records name an account id and an SSN, the SSN a number only its field name finds.
_CELL = {"extractedValue": None, "confidence": 0.9, "needsReview": False}
PII_READ: Json = {
    "fileId": "file_scan",
    "floor": 0.8,
    "schema": [
        {"key": "name", "label": "Name", "type": "text"},
        {"key": "accountId", "label": "Account", "type": "text"},
        {"key": "ssn", "label": "SSN", "type": "number"},
    ],
    "records": [
        {
            "values": {"name": "Marcus Bell", "accountId": "BUS-7781", "ssn": 123456789},
            "fields": {
                "accountId": {**_CELL, "value": "BUS-7781", "citation": {"page": 1, "quote": "BUS-7781"}},
                "ssn": {**_CELL, "value": 123456789, "citation": {"page": 1, "quote": "SSN 123456789"}},
            },
        }
    ],
}


async def test_a_viewer_reads_a_waiting_steps_document_read_with_its_account_and_ssn_masked(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    case_id = await typed_case(stack)
    run = await _waiting_with(
        stack, case_id, "pii_read", {"title": "Check the read", "draft": {"document": "scan.pdf", "read": PII_READ}}
    )
    shown = data(await c.get(f"/reviews/{run}", headers=VIEWER))
    assert shown["read"]["records"], shown
    text = json.dumps(shown)
    assert "BUS-7781" not in text and "123456789" not in text, text
    # What says what the read is stays: its file, its field labels and the confidence a person weighs.
    assert shown["read"]["records"][0]["fields"]["ssn"]["confidence"] == 0.9 and "Marcus Bell" in text, text


async def _decided_with_a_correction(s: Stack, read: JsonValue | None = None, fixed: JsonValue | None = None) -> str:
    """A run's step approved by Maya, an Approver, with the account id corrected (or `fixed`, a correction of another
    shape) and an SSN in her reason."""
    c, _ = s
    run = await _waiting_with(
        s,
        await typed_case(s),
        "pii_task",
        {
            "title": "Check the account",
            "editable": {
                "path": "$.nodes.lookup.out",
                "value": read if read is not None else {"name": "Marcus Bell", "accountId": "BUS-7781"},
            },
        },
    )
    fixed = fixed if fixed is not None else {"name": "Marcus Bell", "accountId": "BUS-9902"}
    body = {"decision": "approved", "inputs": {"edited": fixed}, "reason": "SSN 123-45-6789 matches the file"}
    decided = await c.post(f"/reviews/{run}/decision", json=body, headers=REVIEWER)
    assert decided.status_code == 200, decided.text
    return run


async def test_a_person_who_may_not_decide_a_task_reads_its_decided_values_masked(stack: Stack) -> None:  # noqa: F811
    # GET /v1/tasks/{id} gave a Viewer the corrected account id and the SSN the approver wrote in the reason.
    c, _ = stack
    run = await _decided_with_a_correction(stack)
    shown = data(await c.get(f"/v1/tasks/{run}", headers=VIEWER))
    text = json.dumps(shown)
    assert "BUS-9902" not in text and "123-45-6789" not in text and "[account]" in text, text
    assert shown["status"] == "approved" and shown["id"] == run, shown


async def test_an_api_key_reads_its_tasks_decided_values_as_they_are(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    run = await _decided_with_a_correction(stack)
    shown = data(await c.get(f"/v1/tasks/{run}", headers=KEY))
    assert "BUS-9902" in json.dumps(shown["values"]) and "123-45-6789" in shown["reason"], shown


async def test_a_task_decided_with_a_list_of_records_reads_back(stack: Stack) -> None:  # noqa: F811
    # A correction of an extract's records is a list: GET /v1/tasks/{id} answered 500, its values typed as an object.
    c, _ = stack
    records: JsonList = [{"values": {"name": "Marcus Bell", "accountId": "BUS-9902"}}, {"values": {"name": "Ann Lee"}}]
    was: JsonList = [{"values": {"name": "Marcus Bell", "accountId": "BUS-7781"}}, {"values": {"name": "Ann Lee"}}]
    run = await _decided_with_a_correction(stack, was, records)
    read = await c.get(f"/v1/tasks/{run}", headers=KEY)
    assert read.status_code == 200, read.text
    assert data(read)["values"] == records, read.text


async def test_a_task_waiting_in_a_thread_reaches_no_one_but_its_deciders_with_real_values(
    dev_platform: AsyncClient,  # noqa: F811
) -> None:
    # The thread's state, its run's and the team's event streams, and Overview gave James (who asked, a Viewer) and
    # Vera (a Viewer) the account id and the SSN; replaying a decision gave Vera the decided task.
    c = dev_platform
    task, _ = await _task(c)
    james = person("usr_james", ["team_ops"], role="viewer")
    vera = person("usr_vera", ["team_ops"], role="viewer")
    runs = await c.get(f"/v1/threads/{task}/runs", headers=james)
    assert runs.status_code == 200, runs.text
    run_ids = [r["runId"] for r in runs.json()["data"]]
    reads = {
        "state": await c.get(f"/v1/threads/{task}/state", headers=james),
        "team events": await c.get("/v1/events?follow=false", headers=james),
        "overview": await c.get("/v1/overview", headers=vera),
        **{
            f"run events {r}": await c.get(f"/v1/threads/{task}/runs/{r}/events?follow=false", headers=james)
            for r in run_ids
        },
        # A run id sent again replays the run's frames, the waiting step's included; a conversation's turn is a message.
        **{
            f"run replayed {r}": await c.post(
                f"/v1/threads/{task}/runs/stream", json={"message": {"content": ASK}, "runId": r}, headers=james
            )
            for r in run_ids
        },
    }
    approve = person("usr_amy", ["team_ops"], role="approver")
    decided = await c.post(f"/reviews/{task}/decision", json={"decision": "approved"}, headers=approve)
    assert decided.status_code == 200, decided.text
    leaks = {
        name: r.status_code
        for name, r in reads.items()
        if r.status_code != 200 or any(v in _shown(name, r) for v in REAL)
    }
    assert not leaks, leaks
    # A Viewer replaying the decision is refused before the decided task is read back.
    replayed = await c.post(f"/reviews/{task}/decision", json={"decision": "approved"}, headers=vera)
    assert replayed.status_code == 403 and not any(v in replayed.text for v in REAL), replayed.text


@pytest.mark.parametrize(("role", "decides"), [("viewer", False), ("approver", True)])
async def test_a_chat_approval_card_shows_real_values_only_to_who_may_decide_it(
    dev_platform: AsyncClient,  # noqa: F811
    role: str,
    decides: bool,
) -> None:
    """The card a chat's write waits on carried the call's raw inputs to the conversation's owner, live and on reload,
    while the same task in Human Tasks was masked for them."""
    c = dev_platform
    owner = person(f"usr_{role}_asker", ["team_ops"], role=role)
    thread = (await c.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=owner)).json()["data"]
    sent = await c.post(
        f"/chat/threads/{thread['id']}/messages",
        json={"content": ASK},
        headers={**owner, "Accept": "text/event-stream"},
    )
    cards = [e["widget"] for e in sse_events(sent.text) if e["type"] == "widget" and e["widget"]["kind"] == "approval"]
    done = [e["message"] for e in sse_events(sent.text) if e["type"] == "done"]
    read = await c.get(f"/chat/threads/{thread['id']}", headers=owner)
    messages: list[Json] = read.json()["data"]["messages"]
    stored = [
        w for m in messages for w in cast(JsonList, m.get("widgets") or []) if cast(Json, w)["kind"] == "approval"
    ]
    assert cards and done and stored, (sent.text, read.text)
    for shown in (json.dumps(cards), json.dumps([m.get("widgets") for m in done]), json.dumps(stored)):
        # The dispute tool's card shows the reason as written, SSN and all; its template leaves the account id out.
        if decides:
            assert "123-45-6789" in shown, shown
        else:
            assert "123-45-6789" not in shown and "[SSN]" in shown, shown
            assert "C-1042" in shown and "request_document" in shown, shown
