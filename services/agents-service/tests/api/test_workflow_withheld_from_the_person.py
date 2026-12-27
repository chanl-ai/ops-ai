"""A granted workflow the turn's person may not run, by failure mode: it is left out of the turn without a word, so
the agent answers that it has no such tool and the person never learns that their role is the reason; the sentence
that says so hands the model the ids of the workflow and its team, which a reply can then show; the visitor of an
embedded page, who is outside the workspace, has the model told of the workflow at all."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel.testing import Answer
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_child_runs import (
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport] - the shared app fixture
)
from tests.api.test_widget_embed import (
    BUILDER,
    INTRANET,
    client,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    page,
    session,
    thread,
)
from tests.api.test_workflow_tools_for_the_person import member

# One the agent holds and the registry has published, and one it holds that was never published.
GRANTED = ["workflow:dispute_email", "workflow:never_published"]


async def withheld(runs: ChildRuns) -> list[str]:
    # Not on ChildRuns yet: read through Any so the missing method fails the test, not the type check.
    told: Any = getattr(runs, "withheld", None)
    assert told is not None, "ChildRuns says which granted workflows the turn's person may not run"
    return list(await told(GRANTED))


@pytest.mark.usefixtures("local_tenant")
async def test_the_turn_names_a_granted_workflow_its_person_may_not_run(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
) -> None:
    _, rt = stack
    runs = ChildRuns(rt)
    with acting_for(member("viewer")):
        assert await runs.offers(GRANTED) == [], "a viewer is not offered the workflow"
        told = await withheld(runs)
        assert len(told) == 1 and "Dispute email" in told[0], told
        ids = [i for i in ("dispute_email", "team_ops") if i in told[0]]
        assert ids == [], f"the sentence names the workflow and holds no id: {ids} in {told[0]!r}"
    with acting_for(member("builder")):
        assert [o.name for o in await runs.offers(GRANTED)] == ["workflow__dispute_email"]
        assert await withheld(runs) == [], "a builder may run it: nothing is withheld"
    assert await withheld(runs) == [], "a turn nobody is in has no person to tell"


async def test_an_embedded_page_is_told_of_no_workflow(
    client: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    script = conftest.scripted

    def heard(messages: list[Json], tools: list[Json]) -> Answer:
        sent.append(json.dumps([messages, tools], ensure_ascii=False))
        return script(messages, tools)

    monkeypatch.setattr(conftest, "scripted", heard)
    made = await client.post(
        "/v1/widget-deployments",
        json={"name": "Disputes help", "agentId": "ag_dispute", "origins": [INTRANET]},
        headers=BUILDER,
    )
    assert made.status_code == 201, made.text
    dep = str(made.json()["data"]["id"])
    token = await session(client, dep)
    url = f"/v1/widget/{dep}/threads/{await thread(client, dep, token)}/messages"
    reply = await client.post(
        url, json={"content": "Hello, what can you do?"}, headers={**page(token), "Accept": "text/event-stream"}
    )
    assert reply.status_code == 200 and sent, reply.text
    # The turn's own request, among those of the chat's memory: the one that carries the agent's instructions.
    [turn] = [x for x in sent if "You are Card Dispute Resolver" in x]
    said = [w for w in ("Dispute email", "dispute_email", "team_ops", "may not run workflows") if w in turn]
    assert said == [], f"an embedded page's model is told of the workflow: {said}"
