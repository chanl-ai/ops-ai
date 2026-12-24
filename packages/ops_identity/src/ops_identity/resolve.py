"""The FastAPI dependencies that turn a request into a `Principal`.

`Identity.principal` serves public routes. Its resolution order is spec section 4's:
1. `Authorization: Bearer <platform token>`: verified locally against the cached key set, for this service's audience
   (I14).
2. An API key, as `X-API-Key: ok_…` or `Authorization: Bearer ok_…`: introspected by platform-service and cached
   for `key_cache_s`, so a revocation takes effect within that time.
3. Dev mode, only when the service was built with a `dev_user`.

The team comes from `X-Team-Id`, chosen among the identity's teams and never trusted on its own (I1). An API key's
scopes are enforced here from the HTTP method, so no route can forget to: a read key is refused on every method
that writes (I9).

`ServiceAuth.principal` serves internal routes only. It accepts only service tokens, signed with a calling service's
own key and never with the key user tokens are signed with, so neither kind of token works on the other's routes,
and a key bound to one service cannot speak for another (I13).
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import replace
from typing import Annotated, Any, Literal, cast, get_args

from fastapi import Header, Request

from ops_policy import Ed25519Signer, Ed25519Verifier, TokenError, header_of, mint, verify
from ops_service_kit.errors import Forbidden, Unauthorized, ValidationFailed
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import a_list, an_object
from ops_service_kit.request_timing import note_key

from .acting_for import ActingForPerson, person_of
from .acting_for import refused as acting_for_refused
from .jwks import JwksCache, JwksFetch
from .principal import Principal

Introspect = Callable[[str], Awaitable[Json | None]]
# The tenant's permission version now, from platform-service; it rises with every role, grid, assignment, membership
# or policy change.
CurrentVersion = Callable[[str], Awaitable[int | None]]
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# An API key's scopes, in the order a key lists them, and what each lets it call: a key without `write` may only send
# READ_METHODS (`Identity.__call__`). platform-service creates keys with these and lists them on
# GET /v1/settings/lookups.
KeyScope = Literal["read", "write"]
KEY_SCOPES: dict[KeyScope, str] = {
    "read": "Read: look things up, never change them",
    "write": "Write: start runs and change records",
}
assert tuple(KEY_SCOPES) == get_args(KeyScope), "every key scope needs its label, in order"
KEY_PREFIX = "ok_"
log = get_logger(__name__)


def is_api_key(authorization: str | None, x_api_key: str | None) -> bool:
    """Whether a request carries an API key, in either header: a route that only a person may call (AI Risk) refuses
    it with a code that says so, before reading any credential."""
    if x_api_key:
        return True
    scheme, _, token = (authorization or "").partition(" ")
    return scheme.lower() == "bearer" and token.strip().startswith(KEY_PREFIX)


def _refused() -> Unauthorized:
    return Unauthorized("Sign in, or send a valid API key.")


def _pick_team(team_ids: list[str], requested: str | None) -> str:
    if requested is None:
        if len(team_ids) != 1:
            raise ValidationFailed("Choose a team with the X-Team-Id header.", code="team_required")
        return team_ids[0]
    if requested not in team_ids:
        raise Forbidden("You are not a member of that team.", code="team_forbidden")
    return requested


class Identity:
    def __init__(
        self,
        *,
        audience: str,
        jwks: JwksFetch,
        introspect: Introspect,
        dev_user: dict[str, Any] | None = None,
        services: ServiceAuth | None = None,
        key_cache_s: float = 30.0,
        current_version: CurrentVersion | None = None,
        version_cache_s: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not audience:
            raise ValueError("an Identity needs the audience its service verifies tokens for")
        self.audience = audience
        self.keys = JwksCache(jwks, audience, clock=clock)
        self.introspect = introspect
        self.dev_user = dev_user
        # Service tokens on public routes: verified against the service keys and capped by their scopes.
        self.services = services
        self.key_cache_s = key_cache_s
        self.clock = clock
        # Keyed by the key's SHA-256, so no key text is held in memory beyond the request.
        self._key_cache: dict[str, tuple[float, Principal]] = {}
        # A person's token carries their roles and grids as of `perm_version`; a token older than the tenant's
        # version is refused, so the client refreshes and every role change decides on the next request.
        self.current_version = current_version
        self.version_cache_s = version_cache_s
        self._versions: dict[str, tuple[float, int]] = {}

    async def principal(
        self,
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
        x_api_key: Annotated[str | None, Header()] = None,
        x_team_id: Annotated[str | None, Header()] = None,
        x_dev_user: Annotated[str | None, Header()] = None,
    ) -> Principal:
        scheme, _, bearer = (authorization or "").partition(" ")
        token = bearer if scheme.lower() == "bearer" and bearer else None
        if x_api_key or (token and token.startswith(KEY_PREFIX)):
            p = await self._from_key(x_api_key or token or "", x_team_id)
            if "write" not in p.scopes and request.method.upper() not in READ_METHODS:
                raise Forbidden("This API key may only read.", code="scope_required")
            return p
        if token and self.services is not None and self.services.signs(token):
            return self._from_service(token, x_team_id)
        if token:
            return await self._from_token(token, x_team_id)
        if self.dev_user is not None:
            return self._dev(x_dev_user, x_team_id)
        raise _refused()

    async def bearer(
        self, authorization: str | None, team: str | None = None, *, resource: str | None = None
    ) -> Principal:
        """The caller behind `Authorization: Bearer` on a route FastAPI does not resolve (tools-service's MCP adapter):
        an API key or a person's token, acting in `team` (403 `team_forbidden` when the key or token is not in
        it). No HTTP-method read gate: every MCP request is a POST, and that route keeps a key to what it may run. A
        service token, the dev caller and a missing credential are refused. With `resource`, a person's token must name
        that address as its audience (an assistant's token); a console token, whose audience is the services, is
        refused."""
        scheme, _, given = (authorization or "").partition(" ")
        token = given if scheme.lower() == "bearer" and given else None
        if token is None:
            raise _refused()
        if token.startswith(KEY_PREFIX):
            return await self._from_key(token, team)
        if self.services is not None and self.services.signs(token):
            raise _refused()
        return await self._from_token(token, team, resource=resource)

    async def acting_for(self, token: str, caller: Principal) -> ActingForPerson:
        """The person `caller` (a service) says its call acts for, from the acting-for token platform-service signed:
        its own `kind`, minted for this service, in the call's tenant and team. In dev a token the calling
        service signed itself is accepted instead, since no platform-service runs; a platform stack never takes one."""
        if caller.kind != "service":
            raise acting_for_refused("only a service call names whom it acts for")
        try:
            kid = str(header_of(token).get("kid", ""))
            verifier = await self.keys.verifier(kid)
            if verifier is None and self.dev_user is not None and self.services is not None:
                trusted = self.services.verifiers.get(kid)
                verifier = trusted[0] if trusted is not None else None
            if verifier is None:
                raise acting_for_refused("it is not signed by platform-service")
            claims = verify(token, verifier)
        except TokenError as e:
            raise acting_for_refused("it does not verify") from e
        return person_of(claims, service=caller.sub, tenant_id=caller.tenant_id, team_id=caller.team_id)

    def _from_service(self, token: str, team: str | None) -> Principal:
        """A service on a public route acts in the one team its signed token names; a header never widens it."""
        assert self.services is not None
        p = self.services.resolve(token)
        if not p.tenant_id:
            raise _refused()
        if p.team_id is None:
            raise Forbidden("A service token on this route names its team.", code="team_required")
        if team is not None and team != p.team_id:
            raise Forbidden("The service token is bound to another team.", code="team_forbidden")
        return p

    async def _from_token(self, token: str, team: str | None, *, resource: str | None = None) -> Principal:
        try:
            kid = str(header_of(token).get("kid", ""))
            verifier = await self.keys.verifier(kid)
            if verifier is None:
                raise _refused()
            if resource is not None:
                # The same key, bound to the address in place of this service's name.
                verifier = replace(verifier, audience=resource)
            claims = verify(token, verifier)
        except TokenError as e:
            raise _refused() from e
        if claims.get("kind", "person") != "person":
            raise _refused()
        named: list[Any] = claims.get("team_ids") or []
        team_ids = [str(t) for t in named]
        version = claims.get("perm_version")
        await self._require_current(str(claims["tenant_id"]), version if isinstance(version, int) else None)
        return person_from_claims(claims, team_ids=team_ids, team_id=_pick_team(team_ids, team))

    async def _require_current(self, tenant_id: str, version: int | None) -> None:
        if self.current_version is None:
            return
        now = self.clock()
        cached = self._versions.get(tenant_id)
        current = cached[1] if cached is not None else None
        if cached is None or cached[0] <= now:
            try:
                found = await self.current_version(tenant_id)
            except Exception as e:
                # platform-service unreachable: the last version seen, else the token, decides.
                log.warning("permission version unavailable", tenant=tenant_id, error=type(e).__name__)
                found = None
            if found is not None:
                current = found
                self._versions[tenant_id] = (now + self.version_cache_s, found)
        if current is not None and (version is None or version < current):
            raise Unauthorized(
                "Your roles or permissions changed since this token was issued. Refresh it or sign in again.",
                code="permissions_changed",
            )

    async def _from_key(self, api_key: str, team: str | None) -> Principal:
        digest = hashlib.sha256(api_key.encode()).hexdigest()
        now = self.clock()
        cached = self._key_cache.get(digest)
        if cached is not None and cached[0] > now:
            p = cached[1]
        else:
            found = await self.introspect(api_key)
            if found is None:
                self._key_cache.pop(digest, None)
                raise _refused()
            key = an_object(found["apiKey"], "the key's apiKey") if found.get("apiKey") else {}
            target = key.get("target")
            p = Principal(
                kind="api_key",
                sub=str(found["sub"]),
                email=str(found.get("email", "")),
                name=str(found.get("name", "")),
                tenant_id=str(found["tenantId"]),
                team_id=str(found["teamId"]),
                team_ids=[str(found["teamId"])],
                roles={},
                scopes=[str(s) for s in a_list(found.get("scopes", []), "the key's scopes")],
                auth_method="api_key",
                policies=dict(an_object(found["policies"], "the key's policies")) if found.get("policies") else {},
                key_id=str(key.get("id") or "") or None,
                key_target=an_object(target, "the key's target") if target else None,
            )
            if self.key_cache_s > 0:
                self._key_cache[digest] = (now + self.key_cache_s, p)
        note_key(p.key_id)
        if team is not None and team != p.team_id:
            raise Forbidden("This API key is bound to another team.", code="team_forbidden")
        return p

    def _dev(self, email: str | None, team: str | None) -> Principal:
        """The fixed dev user; `X-Dev-User` names a second person (email and name), and `X-Team-Id` picks the team,
        defaulting to the dev user's own."""
        user = self.dev_user or {}
        chosen = team or user.get("team_id")
        return Principal(
            kind="person",
            sub=user.get("sub", "usr_dev"),
            email=email or user.get("email", ""),
            name=email or user.get("name", ""),
            tenant_id=user.get("tenant_id", "local"),
            team_id=chosen,
            team_ids=[chosen] if chosen else [],
            roles={},
            scopes=[],
            auth_method="dev",
            policies=dict(user.get("policies") or {}),
        )


class ServiceAuth:
    """Internal routes. `verifiers` maps each trusted kid to its verifier and the service bound to it (None: any).
    `tenant_scoped` mounts require the tenant the call acts for; introspection runs before a tenant is known and is
    the one mount built without it."""

    def __init__(
        self,
        *,
        audience: str,
        verifiers: Mapping[str, tuple[Ed25519Verifier, str | None]],
        tenant_scoped: bool = True,
        scopes: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        if any(v.audience != audience for v, _ in verifiers.values()):
            raise ValueError("every service verifier must be bound to this service's audience")
        self.audience = audience
        self.verifiers = dict(verifiers)
        self.tenant_scoped = tenant_scoped
        # Calling service name to the scopes it may hold here; a token listing any other is refused (the caller signs
        # its own token, so only the callee can cap it). The dev key signs for any name and is capped the same way.
        self.scopes = {k: frozenset(v) for k, v in (scopes or {}).items()}

    async def principal(self, authorization: Annotated[str | None, Header()] = None) -> Principal:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise Unauthorized("This route is internal and needs a service token.")
        return self.resolve(token)

    def signs(self, token: str) -> bool:
        """Whether `token` names a kid this service trusts for service tokens."""
        try:
            return str(header_of(token).get("kid", "")) in self.verifiers
        except TokenError:
            return False

    def resolve(self, token: str) -> Principal:
        try:
            trusted = self.verifiers.get(str(header_of(token).get("kid", "")))
            if trusted is None:
                raise _refused()
            verifier, bound = trusted
            claims = verify(token, verifier)
        except TokenError as e:
            raise _refused() from e
        sub = str(claims.get("sub", ""))
        tenant = claims.get("tenant_id")
        if claims.get("kind") != "service" or not sub.startswith("service:"):
            raise _refused()
        if bound is not None and sub != f"service:{bound}":
            raise _refused()
        if self.tenant_scoped and not tenant:
            raise _refused()
        team = claims.get("team_id")
        scopes: list[Any] = claims.get("scopes") or []
        allowed = self.scopes.get(sub.removeprefix("service:"), frozenset())
        if not {str(x) for x in scopes} <= allowed:
            raise _refused()
        return Principal(
            kind="service",
            sub=sub,
            email="",
            name=sub,
            tenant_id=str(tenant or ""),
            team_id=str(team) if team else None,
            team_ids=[str(team)] if team else [],
            roles={},
            scopes=[str(x) for x in scopes],
            auth_method="service",
        )


def mint_service_token(
    signer: Ed25519Signer,
    *,
    service: str,
    audience: str,
    tenant_id: str | None,
    ttl_s: int = 60,
    scopes: list[str] | None = None,
    team_id: str | None = None,
) -> str:
    """A short token one service presents to another, naming the tenant it acts for as a claim; None only for
    introspection, which comes before a tenant is known. `scopes` (`area:action`, checked by ops_access) and `team_id`
    say what it may do and in which team; both are signed, so no query or body can widen them."""
    claims: dict[str, str | list[str]] = {"sub": f"service:{service}", "kind": "service", "aud": audience}
    if tenant_id is not None:
        claims["tenant_id"] = tenant_id
    if scopes:
        claims["scopes"] = list(scopes)
    if team_id is not None:
        claims["team_id"] = team_id
    return mint(claims, signer, ttl_s=ttl_s)


def person_from_claims(claims: Json, *, team_ids: list[str], team_id: str | None) -> Principal:
    """A person as a verified token's claims name them and what they may do; one shape for a session and an
    acting-for token, so ops_access decides the same from either."""
    # A claim left out (or empty) is none; one of another shape fails the request, as `.items()` on it did.
    roles_claim = an_object(claims["roles"], "the token's roles") if claims.get("roles") else {}
    access_claim = an_object(claims["access"], "the token's access") if claims.get("access") else {}
    version = claims.get("perm_version")
    policies = an_object(claims["policies"], "the token's policies") if claims.get("policies") else {}
    grids_claim = an_object(claims["grids"], "the token's grids") if claims.get("grids") else {}
    return Principal(
        kind="person",
        sub=str(claims["sub"]),
        email=str(claims.get("email", "")),
        email_verified=claims.get("email_verified") is True,
        name=str(claims.get("name", "")),
        tenant_id=str(claims["tenant_id"]),
        team_id=team_id,
        team_ids=team_ids,
        roles={str(k): str(v) for k, v in roles_claim.items()},
        scopes=[],
        auth_method="session" if claims.get("auth_method") != "dev" else "dev",
        access={str(k): [str(r) for r in a_list(v, "a team's roles")] for k, v in access_claim.items()},
        grids={
            str(r): {str(a): str(x) for a, x in an_object(g, "a role's grid").items()} for r, g in grids_claim.items()
        },
        permission_version=int(version) if isinstance(version, int) else None,
        policies={str(k): v for k, v in policies.items()},
        security_team=str(claims["security_team"]) if claims.get("security_team") else None,
        client_id=str(claims["client_id"]) if claims.get("client_id") else None,
        client_name=str(claims["client_name"])[:120] if claims.get("client_name") else None,
    )


def principal_of(person: ActingForPerson, tenant_id: str) -> Principal:
    """The person an acting-for token names, holding only what the token says they may do in its one team: a
    token without those claims (minted in dev, or before they existed) gives a person with no roles, so every cell
    of theirs is refused."""
    claims: Json = {
        **cast(Json, person.access or {}),
        "sub": person.sub,
        "email": person.email,
        "name": person.name,
        "tenant_id": tenant_id,
    }
    return person_from_claims(claims, team_ids=[person.team_id], team_id=person.team_id)
