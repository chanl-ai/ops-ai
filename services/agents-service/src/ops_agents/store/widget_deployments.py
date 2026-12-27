"""Widget deployments: an agent's chat served to pages on other origins. Each pins the published agent version
it serves and lists the exact origins allowed to use it; the team that owns it is the team its conversations belong
to. Origins are JSON kept whole and never queried (database portability D5)."""

from __future__ import annotations

from typing import Any, ClassVar, Unpack, cast

import sqlalchemy as sa

from ops_store import Guarantee
from ops_store.dialect import locked
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED
from ops_store.team_scope import team_visible

from .base import metadata
from .publish_log import ServingChange, ServingChat, record_live_chat
from .tenancy import RuntimeStore, current_tenant

widget_deployments = sa.Table(
    "widget_deployments",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant, index=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("agent_id", sa.String(64), nullable=False),
    # None: the agent's newest published version, read when a conversation starts ("Latest").
    sa.Column("agent_version", sa.Integer, nullable=True),
    # ["https://intranet.bank.example", ...]: exact scheme://host[:port], no wildcards.
    sa.Column("origins", sa.JSON, nullable=False),
    sa.Column("paused", sa.Boolean, nullable=False, default=False),
    # Set once and never cleared: a retired embed answers no page again.
    sa.Column("retired_at", sa.String(32), nullable=True),
    sa.Column("created_by", sa.String(320), nullable=False),
    sa.Column("created_at", sa.String(32), nullable=False),
    sa.Column("updated_at", sa.String(32), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


class ChatChange(ServingChange, total=False):
    """The columns a change of a web chat writes."""

    name: str
    paused: bool
    updated_at: str


class WidgetDeployments(RuntimeStore):
    # Retiring is a compare-and-set on `retired_at` being empty, so two retires record one time.
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS})

    async def add(self, row: dict[str, Any]) -> None:
        async with self.tx() as c:
            await c.execute(widget_deployments.insert().values(**row))

    async def get(self, deployment_id: str) -> dict[str, Any] | None:
        q = widget_deployments.select().where(
            widget_deployments.c.id == deployment_id,
            widget_deployments.c.tenant_id == current_tenant(),
            team_visible(widget_deployments),
        )
        async with self.tx() as c:
            r = (await c.execute(q)).mappings().first()
        return dict(r) if r is not None else None

    async def for_team(self, team_id: str | None) -> list[dict[str, Any]]:
        q = widget_deployments.select().where(
            widget_deployments.c.tenant_id == current_tenant(), team_visible(widget_deployments)
        )
        if team_id is not None:
            q = q.where(widget_deployments.c.team_id == team_id)
        async with self.tx() as c:
            return [dict(r) for r in (await c.execute(q.order_by(widget_deployments.c.created_at.desc()))).mappings()]

    async def update(
        self, deployment_id: str, *, by: str, review_id: str | None = None, **values: Unpack[ChatChange]
    ) -> None:
        """Changes the web chat; another served version or other websites leave their audit entry with it, naming
        `by` and the review that approved it. The row is locked first, so the entry names what it replaced."""
        mine = sa.and_(
            widget_deployments.c.id == deployment_id,
            widget_deployments.c.tenant_id == current_tenant(),
            team_visible(widget_deployments),
        )
        async with self.tx() as c:
            q = locked(sa.select(widget_deployments).where(mine), widget_deployments)
            held = (await c.execute(q)).mappings().one_or_none()
            if held is None:
                return
            await c.execute(widget_deployments.update().where(mine).values(**values))
            await record_live_chat(c, cast(ServingChat, dict(held)), values, by=by, review_id=review_id)

    async def retire(self, deployment_id: str, at: str) -> bool:
        """False when the embed was retired already."""
        q = (
            widget_deployments.update()
            .where(
                widget_deployments.c.id == deployment_id,
                widget_deployments.c.tenant_id == current_tenant(),
                widget_deployments.c.retired_at.is_(None),
            )
            .values(retired_at=at, updated_at=at)
        )
        async with self.tx() as c:
            return (await c.execute(q)).rowcount == 1
