"""Who is calling, as agents-service's routes read it (api/auth.py resolves it), and the person a chat turn runs for.
Here so that the graphs, which import nothing of the API, can tell a turn with a person from one with none."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field

from ops_identity import Principal as Caller


@dataclass(frozen=True)
class Principal:
    name: str
    email: str
    team_id: str
    # From the verified token or key, or "local" in dev; never from a header, body or path (I1).
    tenant_id: str
    sub: str = ""
    # The teams the person belongs to; for the dev header caller, the one team its request names.
    team_ids: tuple[str, ...] = ()
    # The person's role in team_id from their membership (e.g. admin); None for dev callers and keys.
    role: str | None = None
    # Team to role for every team the person belongs to, from the token; a review is decided by the role in the team
    # that reviews it, which need not be the team the request acts in. Empty for dev callers and keys.
    roles: dict[str, str] = field(default_factory=dict[str, str])
    # An API key of one team, not a person: it may start live runs and cancel its own, never decide.
    is_key: bool = False
    # The verified caller as ops_identity resolved it, which `ops_access.can` decides on; None for a Principal built in
    # code, which `caller_of` rebuilds from the fields above.
    identity: Caller | None = None
    # The dev header caller (dev mode, no roles): every permission, in the one team its request names.
    dev: bool = False
    # A service's call made for the person named here, from a verified X-Acting-For (`maker`).
    for_person: bool = False

    @property
    def actor(self) -> str:
        """Who a save or a publish is recorded under: the email, else the key's or person's subject, so two API keys
        (which have no email) are never one author."""
        return self.email or self.sub or self.name


# The person a chat turn runs for. A workflow or an agent that an agent holds as a tool is offered and started only
# when that person may reach it: the turn's authority is the person's rights and the agent's grants together. A turn
# with no person follows `refused_with_no_person`.
TURN_PERSON: ContextVar[Principal | None] = ContextVar("ops_turn_person", default=None)
