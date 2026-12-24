"""The built-in roles each app declares, as data `catalogue.py` checks against the catalogue at import.

An app adds its roles here, keyed by the app's id. A cell outside the catalogue or an unknown scope fails the import,
so a wrong entry never ships a role that grants something else.
"""

from __future__ import annotations

from typing import TypedDict


class AppGrant(TypedDict):
    area: str
    action: str
    scope: str


class AppRole(TypedDict):
    id: str
    name: str
    description: str
    grants: list[AppGrant]


def _grants(scope: str, area: str, *actions: str) -> list[AppGrant]:
    return [{"area": area, "action": a, "scope": scope} for a in actions]


APP_ROLES: dict[str, tuple[AppRole, ...]] = {
    "risk": (
        {
            "id": "project_contributor",
            "name": "Project contributor",
            "description": (
                "Works on the knowledge and files of the risk projects they are named on, and chats with the team's "
                "agents in their own threads. Opens nothing else in AI Risk."
            ),
            "grants": [
                *_grants("shared", "knowledge", "view", "create", "edit"),
                *_grants("shared", "files", "view", "create", "edit"),
                *_grants("own", "chat", "view", "edit", "delete"),
                *_grants("all", "chat", "run"),
                *_grants("own", "memory", "edit"),
            ],
        },
    ),
}
