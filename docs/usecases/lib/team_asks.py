"""A team that asks a reviewer before a write, for a use case that proves a write is refused without an approval.

A call that names its team follows that team's own `appChanges` entry (a new workspace's default lets a write run), so
a script that checks "write without a token is refused" saves the entry first and puts back what it found."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx
from usecase_harness import as_role, check

ASK_A_REVIEWER = {"ask": True, "answer": "reviewer", "reviewerRole": "reviewer"}


def _entry(people: httpx.Client, team: str, headers: dict[str, str]) -> Any:
    listed = people.get("/v1/policies", headers=headers)
    if listed.status_code != 200:
        raise SystemExit(f"FAIL the policies could not be read ({listed.status_code}): {listed.text[:200]}")
    body = listed.json().get("data")
    rows = body.get("data", []) if isinstance(body, dict) else body or []
    held = next((r.get("value") for r in rows if r.get("key") == "appChanges"), None)
    return held.get(team, {}) if isinstance(held, dict) else {}


@contextmanager
def team_asks_reviewer(people: httpx.Client, team: str) -> Generator[None]:
    """`team` asks a reviewer before a write while the block runs; its own entry is put back afterwards, even when a
    step fails, so a later run on the same database starts from the same rule."""
    headers = as_role(people, "platform", team)
    was = _entry(people, team, headers)
    saved = people.put("/v1/policies/appChanges", json={"value": ASK_A_REVIEWER}, headers=headers)
    check(f"setup: {team} asks a reviewer before a write", saved.status_code == 200, saved.text[:200])
    try:
        yield
    finally:
        # The save moved the team's permission version, which makes the first sign-in's token stale.
        back = people.put("/v1/policies/appChanges", json={"value": was}, headers=as_role(people, "platform", team))
        check(f"cleanup: {team}'s own approval rule is put back", back.status_code == 200, back.text[:200])
