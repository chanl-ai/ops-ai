"""What every service knows about its caller once `ops_identity` has resolved the request (spec section 4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Principal(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["person", "api_key", "service"]
    sub: str
    email: str
    name: str
    # From the token or key, never from a header, body or path (I1).
    tenant_id: str
    # The one team this request acts in; None for a service call, which acts for the tenant.
    team_id: str | None
    team_ids: list[str]
    # Team id to role, from membership when the token was issued.
    roles: dict[str, str]
    # API keys: read, write. Service tokens: `area:action` scopes (ops_access).
    scopes: list[str]
    auth_method: Literal["dev", "session", "api_key", "service"]
    # Team id (or `*` for every team) to the role ids the person holds there, from the token's `access` claim; empty for
    # a token issued before roles were data, which ops_access maps from `roles`.
    access: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    # Role id to its grid as platform-service stored it when the token was issued (`grids` claim, ops_access
    # `encode_grid`): area to action letters. ops_access decides from these, so an admin's edit of a role reaches every
    # service at the next token refresh. Empty for a token issued without it, which the code defaults answer.
    grids: dict[str, dict[str, str]] = Field(default_factory=dict[str, dict[str, str]])
    # The tenant's permission version when the token was issued; ops_access caches role grids under it.
    permission_version: int | None = None
    # The tenant's access policies when the token was issued, key to value; a key missing here has its open
    # default (ops_access.POLICIES), so a token from before policies existed holds nothing back.
    policies: dict[str, Any] = Field(default_factory=dict[str, Any])
    # The workspace's security team when the token was issued, which holds the Security team's actions; None
    # for a token without it, which ops_access answers from the deployment's setting.
    security_team: str | None = None
    # An API key's own id, and the one agent or workflow it may start (`{kind, id, version}`), from introspection only;
    # None for a person, a service, or a key with no target.
    key_id: str | None = None
    # The assistant an MCP token was issued to (the `client_id` claim), which the call log names in place of whatever
    # the assistant says about itself; None for every other caller.
    client_id: str | None = None
    # That client's name as registered and shown on the consent page the person allowed (the `client_name` claim).
    client_name: str | None = None
    key_target: dict[str, Any] | None = None
    # True only when the token says the sign-in provider checked the email (`email_verified: true`). A record matched
    # by email trusts only a verified one; anyone can type an unverified address at a provider.
    email_verified: bool = False

    @property
    def role(self) -> str | None:
        """The caller's role in the current team."""
        return self.roles.get(self.team_id) if self.team_id else None
