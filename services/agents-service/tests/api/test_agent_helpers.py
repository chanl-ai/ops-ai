"""The Helpers tab's list (k-console.html, Helpers tab): the agents a spec may ask or hand over to, named by the
server, and a helper in a team the reader may not view shown by its team only, never by name."""

from __future__ import annotations

from typing import Any

from tests.api.test_action_roles import ADMIN, VIEWER
from tests.api.test_team_default_agent import (
    Stack,
    move,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

SPEC = "/v1/agents/ag_branch/spec"


async def test_helpers_are_named_by_the_server_and_hidden_where_the_reader_may_not_view(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    read = (await c.get(SPEC, headers=ADMIN)).json()["data"]
    spec: dict[str, Any] = {**read["spec"], "agents": [{"id": "ag_dispute", "use": "tool"}]}
    body = {"spec": spec, "baseVersion": read["version"], "baseDigest": read["digest"]}
    saved = await c.put(SPEC, json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text

    [seen] = (await c.get("/v1/agents/ag_branch/helpers", headers=VIEWER)).json()["data"]
    assert (seen["name"], seen["use"], seen["hidden"]) == ("Card Dispute Resolver", "tool", False), seen

    # The helper moves to a team the viewer has no role in after the spec named it.
    await move(rt, "ag_dispute", "team_fraud")
    [hidden] = (await c.get("/v1/agents/ag_branch/helpers", headers=VIEWER)).json()["data"]
    assert (hidden["hidden"], hidden["teamId"]) == (True, "team_fraud"), hidden
    assert hidden.get("name") is None and hidden.get("role") is None, "a helper the reader may not view is not named"
