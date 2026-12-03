"""Saves that name the copy they were made from: the agent spec and skill-draft routes refuse a body without it."""

from __future__ import annotations

from typing import Any, cast

import httpx
from httpx import AsyncClient

from ops_agents.domain.agent_spec import spec_brief

Headers = dict[str, str] | None


async def save_agent(
    c: AsyncClient, agent_id: str, fields: dict[str, Any], *, headers: Headers = None, read_as: Headers = None
) -> httpx.Response:
    """Saves spec keys on the agent the way every tab does: the spec is read as `read_as` (default `headers`), each
    key of `fields` replaces its part (None takes the part out), and the document goes back by PUT naming the copy it
    read. A `note` goes with the save, not into the document. A refused PUT is answered as it came; a saved one is
    followed by a read of the agent as `headers`, answered in its place, as the console's save does."""
    path = f"/v1/agents/{agent_id}/spec"
    opened = cast(dict[str, Any], (await c.get(path, headers=read_as or headers)).json().get("data") or {})
    rest = {k: v for k, v in fields.items() if k != "note"}
    held = cast(dict[str, Any], opened.get("spec") or {})
    spec = {k: v for k, v in {**held, **rest}.items() if v is not None}
    body: dict[str, Any] = {
        "spec": spec,
        "baseVersion": opened.get("version"),
        "baseDigest": opened.get("digest"),
    }
    if "note" in fields:
        body["note"] = fields["note"]
    saved = await c.put(path, json=body, headers=headers)
    if saved.status_code != 200:
        return saved
    return await c.get(f"/v1/agents/{agent_id}", headers=headers)


async def save_skill_draft(
    c: AsyncClient, skill_id: str, fields: dict[str, Any], *, headers: Headers = None, read_as: Headers = None
) -> httpx.Response:
    """The save names the copy it read: the skill is read as `read_as` (default `headers`), then its draft PUT."""
    opened = (await c.get(f"/v1/skills/{skill_id}", headers=read_as or headers)).json()["data"]
    body = {"baseVersion": opened["version"], "baseDigest": opened["digest"], **fields}
    return await c.put(f"/v1/skills/{skill_id}/draft", json=body, headers=headers)


def brief_fields(brief: dict[str, Any]) -> dict[str, Any]:
    """A brief as the brief editor holds it (purpose, never, sections, ...) as the spec's fields: its sections, in
    brief mode, with no plain instructions beside it."""
    return {"brief": spec_brief(brief, ""), "promptMode": "brief", "instructions": None}
