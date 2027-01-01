"""A builder's test of an agent is a real chat thread the server marks test, by failure mode: a person marks
their own chat test to escape counts and memory; a test answers on the published version instead of the draft being
tested; a draft edited between two test messages is served stale; a test remembers things about the builder; test
threads inflate the agent's tasks or crowd the conversations list; the mark changes after the thread starts. Tokens
carry real roles: a builder may test the agent (agents.edit), a viewer may only chat."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.testing import Answer, Reply, Structured, system_text
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, asked, empty_engine, model_on, sse_events
from tests.engine.test_lifecycle_rights import BUILDER, VIEWER
from tests.model_gateway import through_gateway

from ..saves import save_agent
from .role_app import ok, role_app, role_auth

ADVISOR = "ag_branch"


class Recorder:
    """Answers with the marker it finds in the agent's instructions, so a reply says which version ran, and counts the
    memory extractions it is asked for."""

    def __init__(self) -> None:
        self.extractions = 0

    def script(self, messages: list[Json], tools: list[Json]) -> Answer:
        if asked(messages).startswith("<remember>"):
            self.extractions += 1
            return Structured({"memories": []})
        marks = [w for w in system_text(messages).split() if w.startswith("MARK-")]
        return f"ran {marks[-1] if marks else 'published'}"

    def model(self) -> ModelEndpoint:
        return model_on(self.script)


@pytest.fixture
async def stack() -> AsyncIterator[tuple[AsyncClient, Recorder]]:
    recorder = Recorder()
    async with role_app(recorder.model()) as c:
        yield c, recorder


async def _thread(c: AsyncClient, who: dict[str, str], *, test: bool) -> Any:
    return await c.post("/chat/threads", json={"agentId": ADVISOR, "kbIds": [], "test": test}, headers=who)


async def _say(c: AsyncClient, who: dict[str, str], tid: str, text: str = "Hello") -> str:
    res = await c.post(
        f"/chat/threads/{tid}/messages", json={"content": text}, headers={**who, "Accept": "text/event-stream"}
    )
    assert res.status_code == 200, res.text
    done = [e for e in sse_events(res.text) if e.get("type") in ("done", "error")]
    assert done and done[-1]["type"] == "done", done
    return str(done[-1]["message"]["content"])


async def _draft(c: AsyncClient, mark: str) -> None:
    """Edits the agent's instructions without publishing: the new version is a draft."""
    agent = ok(await c.get(f"/v1/agents/{ADVISOR}", headers=BUILDER))
    ok(await save_agent(c, ADVISOR, {"instructions": f"{agent['instructions']} {mark}"}, headers=BUILDER))


async def test_a_test_thread_needs_the_right_to_test(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack
    refused = await _thread(c, VIEWER, test=True)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "role_required", refused.text
    assert ok(await c.get("/chat/threads", params={"test": "true"}, headers=VIEWER))["data"] == []
    made = ok(await _thread(c, BUILDER, test=True), 201)
    assert made["test"] is True
    # A viewer may still chat with the published agent; the thread is not a test.
    assert ok(await _thread(c, VIEWER, test=False), 201)["test"] is False


async def test_a_test_message_runs_the_newest_draft(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack
    await _draft(c, "MARK-DRAFT1")
    test = ok(await _thread(c, BUILDER, test=True), 201)["id"]
    chat = ok(await _thread(c, BUILDER, test=False), 201)["id"]
    assert await _say(c, BUILDER, test) == "ran MARK-DRAFT1"
    assert await _say(c, BUILDER, chat) == "ran published"


async def test_an_edit_between_test_messages_is_what_the_next_one_runs(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack
    await _draft(c, "MARK-ONE")
    tid = ok(await _thread(c, BUILDER, test=True), 201)["id"]
    assert await _say(c, BUILDER, tid) == "ran MARK-ONE"
    await _draft(c, "MARK-TWO")
    assert await _say(c, BUILDER, tid, "Again") == "ran MARK-TWO"


async def test_a_test_thread_remembers_nothing(stack: tuple[AsyncClient, Recorder]) -> None:
    c, recorder = stack
    await _say(c, BUILDER, ok(await _thread(c, BUILDER, test=False), 201)["id"], "I prefer to hear back by email.")
    assert recorder.extractions == 1
    await _say(c, BUILDER, ok(await _thread(c, BUILDER, test=True), 201)["id"], "I prefer to hear back by email.")
    assert recorder.extractions == 1


async def test_test_threads_are_left_out_of_counts(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack

    async def tasks() -> int:
        listed = ok(await c.get("/v1/agents", params={"pageSize": 100}, headers=BUILDER))["data"]
        return int(next(a for a in listed if a["id"] == ADVISOR)["tasks24h"])

    before = await tasks()
    await _say(c, BUILDER, ok(await _thread(c, BUILDER, test=True), 201)["id"])
    assert await tasks() == before
    await _say(c, BUILDER, ok(await _thread(c, BUILDER, test=False), 201)["id"])
    assert await tasks() == before + 1


async def test_the_list_leaves_test_threads_out_unless_asked(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack
    test = ok(await _thread(c, BUILDER, test=True), 201)["id"]
    chat = ok(await _thread(c, BUILDER, test=False), 201)["id"]
    plain = ok(await c.get("/chat/threads", headers=BUILDER))
    tests = ok(await c.get("/chat/threads", params={"test": "true"}, headers=BUILDER))
    assert [t["id"] for t in plain["data"]] == [chat] and plain["data"][0]["test"] is False
    assert [t["id"] for t in tests["data"]] == [test] and tests["data"][0]["test"] is True


async def test_the_test_mark_cannot_be_patched(stack: tuple[AsyncClient, Recorder]) -> None:
    c, _ = stack
    test = ok(await _thread(c, BUILDER, test=True), 201)["id"]
    chat = ok(await _thread(c, VIEWER, test=False), 201)["id"]
    for tid, who, value in ((test, BUILDER, False), (chat, VIEWER, True)):
        res = await c.patch(f"/chat/threads/{tid}", json={"test": value}, headers=who)
        assert res.status_code in (400, 422), res.text
    assert ok(await c.get(f"/chat/threads/{test}", headers=BUILDER))["test"] is True
    assert ok(await c.get(f"/chat/threads/{chat}", headers=VIEWER))["test"] is False


def _filled(usage: dict[str, Any]) -> dict[str, Any]:
    """Usage with its empty fields left out: a read answers them as null, a trace leaves them off."""
    return {k: v for k, v in usage.items() if v is not None}


CACHED = 4


async def test_a_test_reply_says_what_it_spent(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each reply carries its model calls, tokens, cached input tokens, cost and seconds, read with the thread (no
    second request). They come from the model gateway's call log, so this app sends its calls through the gateway in
    process; the provider reports `CACHED` of each call's input as read from its cache."""
    recorder = Recorder()

    def answered_from_cache(messages: list[Json], tools: list[Json]) -> Answer:
        said = recorder.script(messages, tools)
        return Reply(text=said, cached_tokens=CACHED) if isinstance(said, str) else said

    recorded: list[Json] = []

    def kept(event: str, _node: str, data: Json | None = None) -> None:
        if event == "model_call":
            recorded.append(data or {})

    monkeypatch.setattr("ops_agents.api.budgets.emit", kept)
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with (
        empty_engine(database_url) as engine,
        through_gateway(engine, FakeGraphModels(), answered_from_cache, auth=role_auth(settings)) as g,
    ):
        c = g.client
        await _draft(c, "MARK-COST")
        tid = ok(await _thread(c, BUILDER, test=True), 201)["id"]
        await _say(c, BUILDER, tid)
        thread = ok(await c.get(f"/chat/threads/{tid}", headers=BUILDER))
        [reply] = [m for m in thread["messages"] if m["role"] == "assistant"]
        trace = ok(await c.get(f"/v1/threads/{tid}/runs/{reply['runId']}/trace", headers=BUILDER))
        of_reply = list(recorded)
        turn = ok(await c.post(f"/v1/agents/{ADVISOR}/test", json={"message": "Hello"}, headers=BUILDER))
    usage = reply["usage"]
    assert usage["calls"] >= 1 and usage["inputTokens"] > 0 and usage["outputTokens"] > 0, usage
    assert isinstance(usage["cost"], str) and isinstance(usage["seconds"], float), usage
    # One step record per answered call of the reply.
    assert len(of_reply) == usage["calls"], (of_reply, usage)
    assert usage.get("cachedInputTokens") == CACHED * usage["calls"]
    # Each answered call's step record holds the count the gateway's answer reported.
    assert [d.get("cachedInputTokens") for d in recorded] == [CACHED] * len(recorded)
    # The trace's cost is the reply's, from the same call log; each model step carries its own tokens.
    # The reply leaves out a field it has no value for (a test turn's model); the trace sends it as null.
    assert _filled(trace["usage"]) == _filled(usage), (trace["usage"], usage)
    model = [s for s in trace["steps"] if s["kind"] == "model"]
    assert model and all(s["usage"]["inputTokens"] > 0 for s in model), model
    # A turn's own record, and a test turn's answer, hold the cached count of the calls the turn made.
    assert [s["usage"].get("cachedInputTokens") for s in model] == [CACHED * s["usage"]["calls"] for s in model]
    assert sum(s["usage"].get("cachedInputTokens") or 0 for s in model) == usage.get("cachedInputTokens")
    assert turn["usage"].get("cachedInputTokens") == CACHED * turn["usage"]["calls"]


async def test_a_compare_runs_the_same_question_on_two_versions(stack: tuple[AsyncClient, Recorder]) -> None:
    """A test thread started on a saved version runs that version, so the draft and the published answer can
    be read side by side; a version the agent does not have is refused."""
    c, _ = stack
    await _draft(c, "MARK-NEW")
    published = ok(await c.get(f"/v1/agents/{ADVISOR}", headers=BUILDER))["publishedVersion"]
    body: dict[str, Any] = {"agentId": ADVISOR, "kbIds": [], "test": True, "testVersion": published}
    old = ok(await c.post("/chat/threads", json=body, headers=BUILDER), 201)["id"]
    new = ok(await _thread(c, BUILDER, test=True), 201)["id"]
    assert (await _say(c, BUILDER, old), await _say(c, BUILDER, new)) == ("ran published", "ran MARK-NEW")
    missing = await c.post("/chat/threads", json={**body, "testVersion": 999}, headers=BUILDER)
    assert missing.status_code == 422, missing.text
