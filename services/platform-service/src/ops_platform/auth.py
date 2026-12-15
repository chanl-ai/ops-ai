"""Sign-in, renewal, sign-out and API-key introspection: the decisions, with storage behind `IdentityStore`.

A platform token is short-lived (15 minutes) and names every service it may be presented to in `aud`; the session behind
it lives 8 hours and is renewed only by its opaque refresh token, `<session id>.<secret>`, never by the token itself.
The token's `access` names, per team, the role ids the person holds there and `perm_version` the tenant's permission
version when it was issued; ops_access decides from them with no call back here, caching role grids under the version.
The session id in the refresh token picks the session, and is no secret between people who share a workspace: a secret
that matches nothing the session holds fails only its own request, is counted and audited, and leaves the session as it
was. Only the session's own spent token, the previous one after the grace window, is a copy of what it issued, and ends
it. Every refusal is the same 401, whatever the reason, so a caller learns nothing about which part failed, except the
429 for a session whose refused renewals reached the limit; no secret or part of one reaches a log.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Required, TypedDict, cast

from ops_access import ANY_TEAM, BUILTIN_ROLES, base_role
from ops_policy import STEP_UP_TTL_S, Ed25519Signer, TokenError, mint, verify
from ops_service_kit.errors import Forbidden, TooManyRequests, Unauthorized
from ops_service_kit.http import Json
from ops_service_kit.ids import new_id

from .passwords import Passwords
from .store.identity import Grant, IdentityStore, Rotation, SessionRef, User
from .store.policies import PolicyStore
from .store.workspace import WorkspaceStore

AUDIENCE = "platform"
KEY_PREFIX = "ok_"
# A step-up's `kind`: ops_identity refuses it as a session (only "person" resolves), and its `typ` is what
# ops_policy.verify_step_up checks, so neither token passes as the other.
STEP_UP_KIND = "step_up"
STEP_UP_TYPE = "step_up"


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now() -> datetime:
    return datetime.now(UTC)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _refused() -> Unauthorized:
    return Unauthorized("Sign in again.")


class AccessClaims(TypedDict, total=False):
    """What a token says the person may do (`access_claims`); absent `security_team` when the workspace names none."""

    roles: dict[str, str]
    perm_version: int
    access: dict[str, list[str]]
    grids: dict[str, dict[str, str]]
    policies: Json
    security_team: str


class Claims(TypedDict, total=False):
    """A session token's claims as `Auth._claims` writes them; `mint` adds `iat` and `exp`. Read back from a token
    this service signed, the signature vouches for the shape, so it is not checked again."""

    sub: Required[str]
    tenant_id: Required[str]
    sid: Required[str]
    email: str
    name: str
    team_ids: list[str]
    # Absent when the workspace names no Security team.
    security_team: str
    roles: dict[str, str]
    perm_version: int
    access: dict[str, list[str]]
    grids: dict[str, dict[str, str]]
    policies: Json
    kind: str
    auth_method: str
    jti: str
    aud: list[str]
    amr: list[str]
    auth_time: int
    # An assistant's token only.
    client_id: str
    client_name: str
    iat: int
    exp: int


class KeyRefView(TypedDict):
    id: str
    target: Json | None


class PrincipalView(TypedDict, total=False):
    """Who a token or API key stands for, as the session, refresh and introspection replies send it."""

    kind: Required[str]
    sub: Required[str]
    email: Required[str]
    name: Required[str]
    tenantId: Required[str]
    teamId: Required[str | None]
    teamIds: Required[list[str]]
    roles: Required[dict[str, str]]
    scopes: Required[list[str]]
    authMethod: Required[str]
    policies: Json
    apiKey: KeyRefView


@dataclass(frozen=True)
class Issued:
    token: str
    refresh_token: str
    expires_at: str
    principal: PrincipalView


@dataclass(frozen=True)
class StepUpIssued:
    token: str
    expires_at: str


# The methods an SSO session has; its step-up goes back to its identity provider, never to a password.
SSO_METHODS = frozenset({"oidc", "saml"})


async def access_claims(
    store: IdentityStore, workspace: WorkspaceStore | None, user: User, now: datetime, *, team: str | None = None
) -> AccessClaims:
    """What a token says the person may do, as ops_access reads it: roles, role ids per team, the role grids, the
    permission version, the access policies and the security team. With `team`, only the roles that apply there. One
    owner for a session, an assistant's token and an acting-for token, so a service decides the same from each."""
    roles = await store.roles(user.tenant_id, user.id)
    version = await store.permission_version(user.tenant_id)
    access = await store.access(user.tenant_id, user.id, now=_iso(now))
    policies = await PolicyStore(store.db).token_values(user.tenant_id)
    if team is not None:
        roles = {t: r for t, r in roles.items() if t == team}
        access = {t: r for t, r in access.items() if t in (team, ANY_TEAM)}
    # The stored cells of every role the person holds, so an admin's edit of a role decides in every service, and of
    # every built-in role, so a refusal names who holds a cell in this workspace.
    held = {base_role(r) for roles in access.values() for r in roles}
    builtin = sorted({r.id for r in BUILTIN_ROLES} - held)
    grids = await store.grids(user.tenant_id, builtin, stored_only=True)
    grids |= await store.grids(user.tenant_id, sorted(held))
    out: AccessClaims = {
        "roles": roles,
        "perm_version": version,
        "access": access,
        "grids": grids,
        "policies": policies,
    }
    # Which team holds the Security-team actions in this workspace, for ops_access; absent when it names none.
    security = await workspace.security_team(user.tenant_id) if workspace else None
    if security:
        out["security_team"] = security
    return out


@dataclass
class Auth:
    store: IdentityStore
    signer: Ed25519Signer
    passwords: Passwords
    audiences: list[str]
    token_ttl_s: int = 900
    session_ttl_s: int = 8 * 3600
    step_up_ttl_s: int = STEP_UP_TTL_S
    # The workspace's security team for the token; unset in tests that build Auth by hand.
    workspace: WorkspaceStore | None = None
    # Seconds the previous refresh token stays accepted after a rotation; 0 accepts none. The app passes the setting.
    refresh_grace_s: int = 0
    # Where every session time comes from; a test moves it to pass the window with no sleep.
    clock: Callable[[], datetime] = utc_now

    async def sign_in(self, email: str, password: str, *, request_id: str, source: str | None = None) -> Issued:
        """`source` is the caller's address behind the install's proxies; its wrong passwords are counted beside the
        email's, so rotating emails from one address locks it too."""
        # Wrong passwords are counted per address before anything says whether it has an account, so an
        # unknown address gets the same 401s and then the same 429 as a known one.
        await self.passwords.screen_email(email, password, source=source)
        found = await self.store.users_by_email(email)
        # The same address in two tenants: sign-in names no tenant (I1), so it refuses rather than picking one.
        if len(found) != 1:
            await self.passwords.refuse_unknown(password)
            await self.passwords.count_email_failure(email, source=source)
            raise _refused()
        method = await self.passwords.check(found[0], password, request_id=request_id)
        if method is None:
            await self.passwords.count_email_failure(email, source=source)
            raise _refused()
        await self.passwords.clear_email_failures(email)
        return await self.start_session(found[0], request_id=request_id, method=method)

    async def start_session(
        self, user: User, *, request_id: str, method: str, provider_id: str | None = None
    ) -> Issued:
        """A new session and its first token, for sign-in, an SSO sign-in and an accepted invite. `method` is how
        the person proved who they are (dev, password, oidc, saml); every token of the session carries it. A closed
        workspace lets only its owner in, and only after they have proved who they are, so the refusal says
        nothing to someone who has not."""
        match await self.store.workspace_open_to(user.tenant_id, user.id):
            case "closed":
                raise Forbidden("This workspace is closed.", code="workspace_closed")
            case "gone":
                raise _refused()
            case _:
                pass
        now = self.clock()
        session_id, secret = new_id("ses"), secrets.token_urlsafe(32)
        await self.store.open_session(
            user,
            session_id=session_id,
            auth_method=method,
            refresh_hash=_hash(secret),
            expires_at=_iso(now + timedelta(seconds=self.session_ttl_s)),
            at=_iso(now),
            request_id=request_id,
            provider_id=provider_id,
        )
        return await self._issue(user, session_id, f"{session_id}.{secret}", method, now)

    async def refresh(self, refresh_token: str, *, request_id: str) -> Issued:
        session_id, _, secret = refresh_token.partition(".")
        ref = await self.store.session(session_id) if secret else None
        if ref is None:
            raise _refused()
        # An assistant's renewal is made at /oauth/token, never here, and is left untouched (not rotated, not revoked).
        if await self.store.grant(ref) is not None:
            raise _refused()
        now = self.clock()
        fresh = secrets.token_urlsafe(32)
        # Only hashes are stored, so a retry inside the window gets a new token and the one it let go of becomes the
        # previous. The spent token the retry used is then neither the current nor the previous one: it matches
        # nothing and is refused, like a token two rotations back, with the session left as it is.
        grace_since = _iso(now - timedelta(seconds=self.refresh_grace_s)) if self.refresh_grace_s > 0 else None
        rotated = await self.store.rotate(
            ref,
            presented=_hash(secret),
            replacement=_hash(fresh),
            at=_iso(now),
            request_id=request_id,
            grace_since=grace_since,
        )
        if rotated is Rotation.REFUSED:
            raise await self.renewal_refused(ref, request_id=request_id)
        user = await self.store.user(ref.tenant_id, ref.user_id) if rotated is Rotation.RENEWED else None
        method = await self.store.method(ref) if user else None
        if user is None or method is None:
            raise _refused()
        return await self._issue(user, ref.id, f"{ref.id}.{fresh}", method.auth_method, now)

    async def renewal_refused(
        self, ref: SessionRef, *, request_id: str, team_id: str | None = None
    ) -> Unauthorized | TooManyRequests:
        """Counts and audits one renewal whose secret matched nothing the session holds, and returns the refusal to
        raise. A session id reaches more people than its owner, so the secret is checked first and a mismatch only
        fails its own request; the count caps how many such guesses are tried and audited. Each is counted and audited
        until the limit is reached, then answered 429 with nothing more written."""
        if (locked := await self.passwords.refresh_locked(ref.id)) is not None:
            return locked
        locked = await self.passwords.count_refresh_failure(ref.id)
        await self.store.record_refused_renewal(ref, request_id=request_id, team_id=team_id)
        return locked or _refused()

    async def session_of(self, token: str, *, seen: bool = True) -> tuple[SessionRef, Claims]:
        """The live session behind a token this service issued; a signed-out session is refused at once. `seen`
        records the moment as the session's last seen; a read request passes False and writes nothing."""
        try:
            claims = cast(Claims, verify(token, self.signer.verifier(AUDIENCE), now=self.clock().timestamp()))
        except TokenError as e:
            raise _refused() from e
        # A step-up names the same session but is not one: only a person's token opens the session behind it.
        if claims.get("kind", "person") != "person":
            raise _refused()
        ref = SessionRef(str(claims.get("tenant_id")), str(claims.get("sub")), str(claims.get("sid")))
        at = _iso(self.clock())
        if not await (self.store.touch(ref, at=at) if seen else self.store.live(ref, at=at)):
            raise _refused()
        return ref, claims

    async def sign_out(self, token: str, *, request_id: str) -> None:
        ref, _ = await self.session_of(token)
        await self.store.sign_out(ref, at=_iso(self.clock()), request_id=request_id)

    async def step_up(self, token: str, password: str, *, request_id: str) -> StepUpIssued:
        """A short-lived proof that the signed-in person re-entered their password. A wrong password is told apart from
        a dead session: the caller is already signed in, so the message hides nothing. An SSO session is refused here
        with `wrong_method`: it steps up at its own identity provider."""
        ref, _ = await self.session_of(token)
        method = await self.store.method(ref)
        if method is not None and method.auth_method in SSO_METHODS:
            raise Unauthorized("Confirm it is you with your company sign-in.", code="wrong_method")
        user = await self.store.user(ref.tenant_id, ref.user_id)
        if user is None or method is None:
            raise _refused()
        if await self.passwords.check(user, password, request_id=request_id) is None:
            raise Unauthorized("That password is not right.", code="wrong_password")
        return await self.mint_step_up(ref, user, method=method.auth_method, request_id=request_id)

    def check_step_up(self, ref: SessionRef, step_up: str) -> None:
        """Refuses unless `step_up` is this service's unexpired step-up for the session `ref`: the same person and the
        same session, so a step-up taken in another session or by someone else proves nothing here."""
        try:
            claims = verify(step_up, self.signer.verifier(AUDIENCE), now=self.clock().timestamp())
        except TokenError as e:
            raise Unauthorized("Confirm it is you first.", code="step_up_required") from e
        if (claims.get("typ"), claims.get("sub"), claims.get("sid")) != (STEP_UP_TYPE, ref.user_id, ref.id):
            raise Unauthorized("Confirm it is you first.", code="step_up_required")

    async def mint_step_up(self, ref: SessionRef, user: User, *, method: str, request_id: str) -> StepUpIssued:
        """Signed with the same key as the session token, so every service verifies it through the published key
        set. It names the person by `sub` and `email` and carries the session's `aud`; a service compares the subject
        to the person deciding."""
        now = self.clock()
        claims = {
            "sub": user.id,
            "sid": ref.id,
            "email": user.email,
            "tenant_id": user.tenant_id,
            "kind": STEP_UP_KIND,
            "typ": STEP_UP_TYPE,
            # Unique per token: two minted in the same second are otherwise byte for byte the same.
            "jti": new_id("tok"),
            "aud": [AUDIENCE, *(a for a in self.audiences if a != AUDIENCE)],
        }
        minted = mint(claims, self.signer, ttl_s=self.step_up_ttl_s, now=now.timestamp())
        await self.store.step_up(ref, at=_iso(now), request_id=request_id, method=method)
        return StepUpIssued(token=minted, expires_at=_iso(now + timedelta(seconds=self.step_up_ttl_s)))

    async def issue_for_grant(self, user: User, grant: Grant, refresh_token: str, now: datetime) -> Issued | None:
        """The token an assistant holds for its grant: audience the one MCP address, the one team, and the client. None
        when the person is no longer in that team; the caller ends the grant then, so a renewal never returns a token
        with fewer teams. Any member holds one: tools-service checks tools:run and each tool's right on every call."""
        teams = await self.store.acting_teams(user.tenant_id, user.id, now=_iso(now))
        if grant.team_id not in teams:
            return None
        claims = await self._claims(
            user, grant.id, grant.auth_method, now, audience=[grant.resource], team=grant.team_id,
            client_id=grant.client_id,
        )  # fmt: skip
        # The name the person saw on the consent page and allowed, so a call log names the assistant, not its id.
        client = await self.store.client(grant.client_id)
        if client is not None:
            claims["client_name"] = client.name
        return self._sign(claims, refresh_token, now)

    async def _issue(self, user: User, session_id: str, refresh_token: str, method: str, now: datetime) -> Issued:
        return self._sign(await self._claims(user, session_id, method, now), refresh_token, now)

    async def _claims(
        self,
        user: User,
        session_id: str,
        method: str,
        now: datetime,
        *,
        audience: list[str] | None = None,
        team: str | None = None,
        client_id: str | None = None,
    ) -> Claims:
        found = await access_claims(self.store, self.workspace, user, now, team=team)
        team_ids = await self.store.acting_teams(user.tenant_id, user.id, now=_iso(now))
        if team is not None:
            # An assistant's token names the one team its address names, and only the roles that apply there.
            team_ids = [team]
        claims: Claims = {
            "sub": user.id,
            "sid": session_id,
            "email": user.email,
            "name": user.name,
            "tenant_id": user.tenant_id,
            "team_ids": team_ids,
            **found,
            "kind": "person",
            "auth_method": method,
            # Unique per token: a refresh in the same second as the last one would otherwise repeat it exactly.
            "jti": new_id("tok"),
            "aud": audience or [AUDIENCE, *(a for a in self.audiences if a != AUDIENCE)],
            "amr": [],
            "auth_time": int(now.timestamp()),
        }
        if client_id:
            claims["client_id"] = client_id
        return claims

    def _sign(self, claims: Claims, refresh_token: str, now: datetime) -> Issued:
        token = mint(claims, self.signer, ttl_s=self.token_ttl_s, now=now.timestamp())
        return Issued(
            token=token,
            refresh_token=refresh_token,
            expires_at=_iso(now + timedelta(seconds=self.token_ttl_s)),
            principal=principal_from_claims(claims),
        )


@dataclass
class Keys:
    """API-key introspection, for the internal app; it needs no signing key."""

    store: IdentityStore

    async def introspect(self, api_key: str) -> PrincipalView:
        """`ok_<id>.<secret>` to the key's principal. The secret is compared by hash in constant time (I11)."""
        key_id, _, secret = api_key.removeprefix(KEY_PREFIX).partition(".")
        if not api_key.startswith(KEY_PREFIX) or not secret:
            raise _refused()
        key = await self.store.key(key_id)
        if key is None or not hmac.compare_digest(_hash(secret), key.secret_hash) or not key.usable:
            raise _refused()
        creator = await self.store.user(key.tenant_id, key.created_by)
        if creator is None:
            raise _refused()
        target = await self.store.key_used(key, at=_iso(datetime.now(UTC)))
        view = principal(
            kind="api_key",
            user=creator,
            team_id=key.team_id,
            roles={},
            scopes=key.scopes,
            auth_method="api_key",
        )
        view["teamIds"] = [key.team_id]
        view["policies"] = await PolicyStore(self.store.db).token_values(key.tenant_id)
        # Which key, and what it may start: agents-service records `key:<id>` as a run's starter and refuses anything
        # outside the target.
        view["apiKey"] = {"id": key.id, "target": target.model_dump() if target else None}
        return view


def principal(
    *, kind: str, user: User, team_id: str | None, roles: dict[str, str], scopes: list[str], auth_method: str
) -> PrincipalView:
    return {
        "kind": kind,
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "tenantId": user.tenant_id,
        "teamId": team_id,
        "teamIds": list(roles),
        "roles": roles,
        "scopes": scopes,
        "authMethod": auth_method,
    }


def principal_from_claims(claims: Claims) -> PrincipalView:
    # Each value passes through str() as it always has, so a token's other value types read as they did.
    raw_roles = claims.get("roles") or {}
    raw_teams = claims.get("team_ids") or []
    roles = {str(k): str(v) for k, v in raw_roles.items()}
    teams = [str(t) for t in raw_teams]
    user = User(str(claims["tenant_id"]), str(claims["sub"]), str(claims.get("email", "")), str(claims.get("name", "")))
    view = principal(
        kind=str(claims.get("kind", "person")),
        user=user,
        team_id=teams[0] if len(teams) == 1 else None,
        roles=roles,
        scopes=[],
        auth_method=str(claims.get("auth_method", "")),
    )
    # The token's teams, which for a workspace admin include teams they hold no membership in.
    view["teamIds"] = teams
    view["policies"] = dict(claims.get("policies") or {})
    return view
