# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's brand as rows, a row per save. Every statement is held to the tenant and, through `team_visible`, to
the team."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError

from ops_service_kit.http import Out
from ops_store import isolation
from ops_store.audit import record as record_audit
from ops_store.rows import one
from ops_store.store import Store
from ops_store.team_scope import team_visible

from .files import ROLE, service_outbox, written_brands


class BrandRow(Out):
    version: int
    body: dict[str, JsonValue]
    created_at: datetime


class BrandStore(Store):
    role = ROLE

    async def current(self, team: str) -> BrandRow | None:
        t = written_brands
        q = (
            sa.select(t.c.version, t.c.body, t.c.created_at)
            .where(t.c.tenant_id == isolation.tenant(), t.c.team == team, team_visible(t))
            .order_by(t.c.version.desc())
            .limit(1)
        )
        async with self.tx() as c:
            return await one(c, q, BrandRow)

    async def add(
        self, team: str, version: int, body: dict[str, JsonValue], *, actor: str, at: datetime, changed: list[str]
    ) -> bool:
        """Writes the save and its audit entry together. False when another save took this version first."""
        row = {"tenant_id": isolation.tenant(), "team": team, "version": version, "body": body}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    await c.execute(sa.insert(written_brands).values(**row, created_by=actor, created_at=at))
            except IntegrityError:
                return False
            await record_audit(
                c,
                service_outbox,
                tenant_id=isolation.tenant(),
                team_id=team,
                actor=actor,
                action="files.brand.saved",
                target_kind="written_brand",
                target_id=team,
                summary=f"Saved the team's brand, version {version}",
                detail={"version": version, "changed": [*changed]},
            )
        return True
