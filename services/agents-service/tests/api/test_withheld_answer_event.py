"""A withheld answer reaches kb-service's list even when kb-service is down at the time: the event waits in the outbox
and a later pass delivers it, once. Through a real chat turn and the real relay; kb-service is a poster at the edge."""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from ops_agent_kernel.types import BaseAnswer, KnowledgeFound
from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.knowledge import KbService
from ops_agents.store.outbox import outbox_relay
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.settings import Settings
from tests import conftest
from tests.conftest import SEED, FakeGraphModels, empty_engine, started
from tests.knowledge_fixture import FixtureKnowledge

QUESTION = "What is on the staff canteen menu today?"
RULE = BaseAnswer(shape="answer_with_citations", withhold_uncited=True, no_answer_message="Not in our documents.")


class Withholding(FixtureKnowledge):
    """The fixture knowledge, with every searched base set to withhold an uncited answer."""

    async def search(self, query: str, kb_ids: list[str]) -> KnowledgeFound:
        return KnowledgeFound(await super().search(query, kb_ids), dict.fromkeys(kb_ids, RULE))


class Kb:
    """kb-service's events route as the relay reaches it, refusing every call while it is down."""

    def __init__(self) -> None:
        self.down = True
        self.tried = 0
        self.got: list[tuple[str, dict[str, Any], str, str]] = []

    async def post(self, path: str, body: dict[str, Any], *, tenant: str, team: str) -> dict[str, Any]:
        self.tried += 1
        if self.down:
            raise ConnectionError("kb-service is down")
        self.got.append((path, body, tenant, team))
        return {}


async def test_a_withheld_answer_is_delivered_after_kb_service_comes_back(
    database_url: str, graph_models: FakeGraphModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conftest, "fixture_knowledge", lambda: Withholding(load_catalog(SEED)))
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine, started(engine, settings, graph_models) as (_, c):
        made = await c.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]})
        thread = made.json()["data"]["id"]
        sent = await c.post(
            f"/chat/threads/{thread}/messages", json={"content": QUESTION}, headers={"Accept": "text/event-stream"}
        )
        assert sent.status_code == 200, sent.text
        reply = (await c.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-1]
        assert reply["content"] == RULE.no_answer_message, reply

        kb = Kb()
        relay = outbox_relay(engine, {"kb": kb})
        await relay.once()
        assert kb.tried == 1, "the withheld answer raised no event for kb-service"
        kb.down = False
        relay.clock = lambda: time.time() + 600  # past the backoff
        await relay.once()
        await relay.once()
    [(path, body, _, team)] = kb.got
    assert (path, body["name"], body["teamId"]) == ("/v1/events", "knowledge.answer.withheld", team), body
    assert body["payload"] == {"kbIds": ["kb_people"], "question": QUESTION}, body


@pytest.mark.parametrize("reached", [True, False], ids=["ran_in_part", "not_reached"])
async def test_an_answer_withheld_after_an_unfinished_search_raises_no_event(
    database_url: str, graph_models: FakeGraphModels, monkeypatch: pytest.MonkeyPatch, reached: bool
) -> None:
    def kb_service(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/knowledge-bases/refs":
            return httpx.Response(200, json={"success": True, "data": [{"id": "kb_people", "name": "People"}]})
        if not reached:
            return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "Down."}})
        down = {"lane": "meaning", "reason": "embedding_unavailable: provider_unavailable"}
        rule = {"shape": RULE.shape, "withholdUncited": True, "noAnswerMessage": RULE.no_answer_message}
        found: dict[str, Any] = {
            "passages": [],
            "noAnswer": True,
            "lanes": {"asked": ["keyword", "meaning"], "ran": ["keyword"], "skipped": [down]},
            "answers": {"kb_people": rule},
        }
        return httpx.Response(200, json={"success": True, "data": found})

    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with httpx.AsyncClient(transport=httpx.MockTransport(kb_service), base_url="http://kb") as http:
        client = ServiceClient(http, dev_service_signer(), "agents", "kb", ["knowledge:view"], tenant=lambda: "t_bank")
        monkeypatch.setattr(conftest, "fixture_knowledge", lambda: KbService(client))
        async with empty_engine(database_url) as engine, started(engine, settings, graph_models) as (_, c):
            made = await c.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]})
            thread = made.json()["data"]["id"]
            sent = await c.post(
                f"/chat/threads/{thread}/messages", json={"content": QUESTION}, headers={"Accept": "text/event-stream"}
            )
            assert sent.status_code == 200, sent.text
            reply = (await c.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-1]
            assert reply["noAnswer"] is True, reply
            kb = Kb()
            await outbox_relay(engine, {"kb": kb}).once()
    assert kb.tried == 0, "a question whose search did not finish was sent as unanswered"
