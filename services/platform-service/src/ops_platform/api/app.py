"""platform-service's two apps. The public one serves sign-in, sessions and the key set; the internal one serves
introspection behind the service token and is bound to a port the public host never exposes (I8, I13)."""

# No `from __future__ import annotations`: routes declare dependencies on functions local to each factory, and
# FastAPI resolves string annotations against module globals, where those names do not exist.

import json
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path as FilePath
from typing import Annotated, Any, Literal, TypedDict
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from ops_access import ANY_TEAM, SECURITY_TEAM_ACTIONS
from ops_access.catalogue import ADMIN, FIXED_ROLES, Grant, in_catalogue
from ops_contracts.people import TeamPeople
from ops_identity import KEY_SCOPES, ServiceAuth, ServiceClient, service_verifiers
from ops_identity import Principal as Caller
from ops_identity.acting_for import person_of as acting_person_of
from ops_identity.acting_for import refused as acting_for_refused
from ops_identity.fastapi import Tx
from ops_policy import STEP_UP_TTL_S, CredentialStore, Ed25519Signer, TokenError, verify
from ops_service_kit import narrow
from ops_service_kit.background import BackgroundHealthOut
from ops_service_kit.client_address import client_address, counted_address
from ops_service_kit.credentials import credential_store
from ops_service_kit.errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from ops_service_kit.http import (
    PUBLIC_MARK,
    Envelope,
    ListResult,
    OptionsPage,
    error_responses,
    install_error_handlers,
    mark_public,
    ok,
    operation_id,
    options_page,
    options_window,
)
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import IDS_MAX, ListQuery
from ops_service_kit.request_timing import note_caller
from ops_service_kit.settings import Settings
from ops_signin import PasswordHasher
from ops_store.audit import AUDIT_SCOPE
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import report as background_report

from ..access_check import AccessCheck
from ..acting_for import ActingFor
from ..api_keys import ApiKeys
from ..audit_log import AuditReader, ExportFormat
from ..auth import Auth, Claims, Issued, Keys, PrincipalView, principal_from_claims, utc_now
from ..break_glass import REQUIRED, BreakGlass
from ..oauth import OAuthError, iso
from ..oauth.authorize import Authorizer
from ..oauth.clients import Clients
from ..oauth.metadata import server_metadata
from ..oauth.token import Tokens
from ..passwords import Passwords, email_key_from
from ..policies import Policies
from ..risk import source_for as risk_source_for
from ..risk_corpus import CORPUS_KEY, refuse_generic_write
from ..roles import Roles, permissions_view
from ..signin_options import SignInOptions
from ..signin_settings import ProviderMetadata, SignInSettings
from ..signin_watch import SecurityNotices
from ..sso import Sso
from ..store.audit import AuditLog, record_delivered
from ..store.holders import HolderStore
from ..store.identity import IdentityStore, SessionRef
from ..store.keys import KeyStore
from ..store.lifecycle import LifecycleStore
from ..store.me import MeStore
from ..store.members import Actor, MemberRow, TeamStore
from ..store.policies import PolicyStore
from ..store.risk_assessments import RiskAssessments
from ..store.risk_entries import RiskEntries
from ..store.risk_handover import RiskHandover, hand_over_reviews
from ..store.risk_projects import RiskProjects
from ..store.roles import RoleStore
from ..store.signin import SignInStore
from ..store.signin_secrets import SignInSecretStore
from ..store.teams import TeamAdminStore
from ..store.workspace import WorkspaceStore
from ..team_admin import TeamAdmin
from ..team_usage import AgentsUsage, UsageReader, team_usage
from ..teams import DOING, Members
from ..tenants import install_account
from ..workspace_lifecycle import WorkspaceLifecycle
from .jobs_routes import install_jobs_routes
from .risk_routes import install_risk_decision_route, install_risk_routes
from .schemas import (
    DOMAIN,
    AcceptIn,
    AccessCheckIn,
    AccessCheckOut,
    ActingForIn,
    ActingForOut,
    ApiKeyCreated,
    ApiKeyIn,
    ApiKeyOut,
    ApiKeySummary,
    AuditEventIn,
    AuditEventOut,
    AuditKind,
    AuditPage,
    BreakGlassOut,
    BulkOut,
    ConsentDecided,
    ConsentIn,
    ConsentOut,
    DeleteIn,
    DevPerson,
    DevSignInIn,
    ForgotIn,
    GrantOut,
    Health,
    HoldersOut,
    Introspect,
    InviteBulkOut,
    InviteIn,
    InvitePreview,
    Jwks,
    Me,
    MemberOut,
    MetadataIn,
    MetadataOut,
    OAuthErrorOut,
    OptionsIn,
    OptionsOut,
    PeopleCountOut,
    PermissionsOut,
    PermissionVersionOut,
    PersonName,
    PolicyIn,
    PolicyOut,
    Principal,
    ProviderIn,
    ProviderOut,
    Refresh,
    ReinviteBulkOut,
    ReinviteIn,
    ResetIn,
    RoleCellsIn,
    RoleCreatedOut,
    RoleCreateIn,
    RoleDetail,
    RoleGrantIn,
    RoleGrantOut,
    RoleHolderIn,
    RoleHolderOut,
    RoleIn,
    RoleOut,
    RolePatchIn,
    SessionOut,
    SettingsLookups,
    SignIn,
    SignInSecretIn,
    SignInSecretOut,
    SignInTestOut,
    SignInTestStartOut,
    SsoCompleteIn,
    SsoLink,
    SsoLinked,
    SsoLinkStartIn,
    SsoStarted,
    SsoStartIn,
    StepUpIn,
    StepUpOut,
    StepUpSsoStartIn,
    TeamDeleteCheckOut,
    TeamIn,
    TeamName,
    TeamOut,
    TeamRenameIn,
    TransferIn,
    WhyOut,
    WorkspaceCloseIn,
    WorkspaceNameOut,
    WorkspaceRenameIn,
    WorkspaceStateOut,
    WorkspaceTeamOut,
    WorkspaceTeamsIn,
    WorkspaceTeamsOut,
)

ERRORS = error_responses()
KEY_ID = r"^key_[A-Za-z0-9_-]{1,60}$"
ISO_TIME = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"
INVITE_TOKEN = r"^inv_[A-Za-z0-9_-]{8,64}$"
RECORD_ID = r"^[A-Za-z0-9_-]{1,64}$"
# The audience of an acting-for token sent to the members routes (acting_for.AUDIENCES: tools-service only).
PLATFORM_AUDIENCE = "platform"


def _bearer(authorization: Annotated[str | None, Header()] = None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthorized("Sign in first.")
    return token


class DevTeamRoleView(TypedDict):
    team: str
    role: str


class DevPersonView(TypedDict):
    """A person the dev sign-in page lists, as `DevPerson` sends it."""

    name: str
    email: str
    teams: list[DevTeamRoleView]


class SessionView(TypedDict):
    """A new session as `SessionOut` sends it."""

    token: str
    refreshToken: str
    expiresAt: str
    principal: PrincipalView


def _seeded_people(seed: FilePath) -> list[DevPersonView]:
    """The seed's people as the dev sign-in page lists them: name, email and each team's name with the role."""
    data = json.loads(seed.read_text())
    names = {t["id"]: t["name"] for t in data.get("teams", [])}
    return [
        {
            "name": p["name"],
            "email": p["email"],
            "teams": [{"team": names.get(team, team), "role": role} for team, role in p.get("teams", {}).items()],
        }
        for p in data.get("people", [])
    ]


def _sample_team_people(folder: FilePath) -> list[DevPersonView]:
    """The people of each sample team manifest (`make sample-teams` installs them with the dev password), listed as
    the seed's are: name, email and the team's name with their role. A manifest that does not parse is skipped."""
    listed: list[DevPersonView] = []
    for manifest in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(manifest.read_text())
            team = data["team"]["name"]
            listed += [
                DevPersonView(name=p["name"], email=p["email"], teams=[DevTeamRoleView(team=team, role=p["role"])])
                for p in data.get("people", [])
            ]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return listed


def _dev_sign_in(
    app: FastAPI,
    auth: Auth,
    store: IdentityStore,
    demo_password: str,
    people: list[DevPersonView],
    *,
    sample_teams: FilePath | None,
) -> None:
    """One-click sign-in for the seeded demo people and the installed sample teams' people. Mounted only in dev,
    where they share the demo password: elsewhere both routes do not exist. The password is applied here and never
    sent to the browser, and only a listed email can be signed in this way. A sample team's person is listed once
    their account exists, so the page never offers someone `make sample-teams` has not installed."""

    async def listed() -> list[DevPersonView]:
        seeded = {p["email"].lower() for p in people}
        sample = _sample_team_people(sample_teams) if sample_teams else []
        extra = [p for p in sample if p["email"].lower() not in seeded]
        installed = [p for p in extra if await store.users_by_email(p["email"])]
        return people + installed

    @app.get("/v1/auth/dev-people", tags=["auth"], response_model=Envelope[list[DevPerson]], responses=ERRORS)
    async def dev_people() -> Any:  # pyright: ignore[reportUnusedFunction]
        return ok(await listed())

    @app.post("/v1/auth/dev-sign-in", tags=["auth"], response_model=Envelope[SessionOut], responses=ERRORS)
    async def dev_sign_in(body: DevSignInIn) -> Any:  # pyright: ignore[reportUnusedFunction]
        if body.email.lower() not in {p["email"].lower() for p in await listed()}:
            raise NotFound("A seeded demo person with that email")
        return ok(_issued(await auth.sign_in(body.email, demo_password, request_id=new_id("req"))))


def _issued(i: Issued) -> SessionView:
    return {"token": i.token, "refreshToken": i.refresh_token, "expiresAt": i.expires_at, "principal": i.principal}


def create_public_app(
    store: IdentityStore,
    signer: Ed25519Signer,
    *,
    demo_password: str | None,
    audiences: list[str],
    dev_people: FilePath | None = None,
    sample_teams: FilePath | None = None,
    cors_origins: list[str] | None = None,
    token_ttl_s: int = 900,
    step_up_ttl_s: int = STEP_UP_TTL_S,
    signin: SignInOptions | None = None,
    services: ServiceAuth | None = None,
    usage: UsageReader | None = None,
    credentials: CredentialStore | None = None,
    refresh_grace_s: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    """`signin` unset takes its values from settings, with no mail sender and no public or console URL. `services`
    verifies the service tokens the few routes open to services accept (a policy read); unset, settings' keys.
    `usage` reads what still runs in a team; unset, agents-service at settings' agents URL. `credentials` seals the
    workspaces' sign-in secrets; unset, the store the settings choose. `refresh_grace_s` is how long a rotated console
    refresh token is still accepted; unset, settings'. `clock` is where sessions read the time; unset, the real one,
    and a test passes its own to pass the window with no sleep."""
    sign = signin or SignInOptions.from_settings(Settings())
    signin_store = SignInStore(store.db)
    signin_secrets = SignInSecretStore(store.db, credentials or credential_store(Settings()))
    passwords = Passwords(
        identity=store,
        store=signin_store,
        hasher=PasswordHasher(iterations=sign.password_iterations),
        demo_password=demo_password,
        min_length=sign.password_min_length,
        mail=sign.mail,
        console_url=sign.console_url,
        reset_ttl_s=sign.reset_ttl_s,
        email_key=email_key_from(signer.private_text()),
        limits=sign.limits,
    )
    auth = Auth(
        store,
        signer,
        passwords,
        audiences,
        token_ttl_s=token_ttl_s,
        step_up_ttl_s=step_up_ttl_s,
        workspace=WorkspaceStore(store.db),
        refresh_grace_s=Settings().platform_refresh_grace_seconds if refresh_grace_s is None else refresh_grace_s,
        clock=utc_now if clock is None else clock,
    )
    sso = Sso(
        auth=auth,
        identity=store,
        store=signin_store,
        # Identity providers are outside services, so this client is not a ServiceClient; its timeout is the setting's.
        http=httpx.AsyncClient(timeout=sign.http_timeout_s, transport=sign.transport),
        public_url=sign.public_url,
        console_url=sign.console_url,
        secrets=signin_secrets,
        flow_ttl_s=sign.flow_ttl_s,
        sp_key=sign.saml_sp_key,
        sp_certificate=sign.saml_sp_certificate,
        fetch=sign.fetch,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        # Reviews saved before they had ids are handed to the Reviews queue once, on a stored install with AI Risk on.
        now = Settings()
        if now.feature_flags.on("risk_area") and now.risk_source == "stored":
            await hand_over_reviews(RiskHandover(store.db), at=now_iso())
        yield

    app = FastAPI(
        title="Ops AI platform service", version="0.1.0", generate_unique_id_function=operation_id, lifespan=lifespan
    )
    install_error_handlers(app)
    mark_public(app)
    if cors_origins:
        # The console runs on another origin. Bearer tokens, not cookies, so no credentials mode.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Team-Id"],
            # The audit export's file name; a browser hides every other response header from another origin.
            expose_headers=["Content-Disposition"],
            max_age=600,
        )
    jwks = Jwks.model_validate({"keys": [signer.public_jwk()]})

    @app.get("/v1/health", name="get", tags=["health"], response_model=Health)
    async def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/health/background", name="background", tags=["health"], response_model=BackgroundHealthOut)
    async def health_background() -> BackgroundHealthOut:  # pyright: ignore[reportUnusedFunction]
        """This service's background processes and their state; counts and error types only, no record's data."""
        return BackgroundHealthOut.model_validate(
            {"processes": background_report(await LOCAL_BEATS.read(), "platform", time.time())}
        )

    @app.get("/.well-known/jwks.json", tags=["auth"], response_model=Jwks)
    async def jwks_document(response: Response) -> Jwks:  # pyright: ignore[reportUnusedFunction]
        response.headers["Cache-Control"] = "public, max-age=300"
        return jwks

    # The sign-in routes (/v1/auth/*, /oauth/*, invites, key introspection) take no `Tx`: each store call commits on
    # its own, so a failed-attempt count, a refusal's audit row or a reused refresh token's ended session survives the
    # 401 or 429 that follows it (tests/test_signin_lockout.py goes red under one request transaction). Routes that
    # call an identity provider, DNS, the credential store, mail or agents-service take none either, so no
    # transaction is open during the call. Every other route reads and writes in one request transaction.
    @app.post("/v1/auth/sign-in", tags=["auth"], response_model=Envelope[SessionOut], responses=ERRORS)
    async def sign_in(body: SignIn, request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
        source = counted_address(request, sign.trusted_proxies, dev=sign.dev)
        return ok(_issued(await auth.sign_in(body.email, body.password, request_id=new_id("req"), source=source)))

    if demo_password is not None and dev_people is not None:
        _dev_sign_in(app, auth, store, demo_password, _seeded_people(dev_people), sample_teams=sample_teams)

    @app.get("/v1/auth/session", tags=["auth"], response_model=Envelope[Principal], responses=ERRORS)
    async def session(token: Annotated[str, Depends(_bearer)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        _, claims = await auth.session_of(token, seen=False)
        return ok(principal_from_claims(claims))

    @app.post("/v1/auth/refresh", tags=["auth"], response_model=Envelope[SessionOut], responses=ERRORS)
    async def refresh(body: Refresh) -> Any:  # pyright: ignore[reportUnusedFunction]
        return ok(_issued(await auth.refresh(body.refresh_token, request_id=new_id("req"))))

    @app.post("/v1/auth/step-up", tags=["auth"], response_model=Envelope[StepUpOut], responses=ERRORS)
    async def step_up(body: StepUpIn, token: Annotated[str, Depends(_bearer)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The signed-in person re-enters their password and gets a five-minute step-up token for money decisions."""
        issued = await auth.step_up(token, body.password, request_id=new_id("req"))
        return ok({"token": issued.token, "expiresAt": issued.expires_at})

    @app.post("/v1/auth/sign-out", tags=["auth"], status_code=204, responses=ERRORS)
    async def sign_out(token: Annotated[str, Depends(_bearer)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        await auth.sign_out(token, request_id=new_id("req"))
        return Response(status_code=204)

    @app.post("/v1/auth/options", tags=["auth"], response_model=Envelope[OptionsOut], responses=ERRORS)
    async def sign_in_options(body: OptionsIn) -> Any:  # pyright: ignore[reportUnusedFunction]
        """How an email signs in: a password, the workspace's SSO provider, or both. It reads the email's domain only,
        so it says nothing about whether an account exists."""
        return ok(await sso.options(body.email))

    @app.post("/v1/auth/sso/start", tags=["auth"], response_model=Envelope[SsoStarted], responses=ERRORS)
    async def sso_start(body: SsoStartIn) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Where to send the browser to sign in at the email domain's provider, and the flow key that browser keeps
        to finish."""
        if body.provider is not None:
            started = await sso.start_tile(body.provider, next_path=body.next)
        else:
            started = await sso.start(body.email or "", next_path=body.next, invite=body.invite)
        return ok({"redirectUrl": started.redirect_url, "flowKey": started.flow_key})

    @app.get("/v1/auth/oidc/callback", tags=["auth"], status_code=303, responses=ERRORS)
    async def oidc_callback(  # pyright: ignore[reportUnusedFunction]
        state: Annotated[str, Query(max_length=200)] = "",
        code: Annotated[str, Query(max_length=2000)] = "",
    ) -> RedirectResponse:
        """The provider sends the browser back here; it goes on to the console with a one-time code or an error."""
        return RedirectResponse(await sso.oidc_answer(state=state, code=code), status_code=303)

    @app.get(
        "/v1/auth/saml/metadata",
        tags=["auth"],
        response_class=Response,
        responses={
            200: {"content": {"application/samlmetadata+xml": {"schema": {"type": "string"}}}},
            **ERRORS,
        },
    )
    async def saml_metadata() -> Response:  # pyright: ignore[reportUnusedFunction]
        """The SAML service provider metadata a bank's identity provider imports: entity id, consumer URL and the
        certificate for signed requests and encrypted assertions. Public: it holds nothing secret."""
        return Response(await sso.sp_metadata(), media_type="application/samlmetadata+xml")

    @app.get(
        "/v1/auth/saml/metadata/{sp_id}",
        tags=["auth"],
        response_class=Response,
        responses={
            200: {"content": {"application/samlmetadata+xml": {"schema": {"type": "string"}}}},
            **ERRORS,
        },
    )
    async def saml_provider_metadata(  # pyright: ignore[reportUnusedFunction]
        sp_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,40}$")],
    ) -> Response:
        """One provider's own SAML service provider metadata: its entity id and consumer URL. Public."""
        return Response(await sso.sp_metadata(sp_id), media_type="application/samlmetadata+xml")

    async def _saml_post(request: Request, sp_id: str | None) -> RedirectResponse:
        raw = await request.body()
        if len(raw) > 512 * 1024:
            raise ValidationFailed("The SAML response is too large.", code="saml_too_large")
        form = {k: v[0] for k, v in parse_qs(raw.decode(errors="replace")).items()}
        target = await sso.saml_answer(
            relay_state=form.get("RelayState", ""), saml_response=form.get("SAMLResponse", ""), sp_id=sp_id
        )
        return RedirectResponse(target, status_code=303)

    @app.post("/v1/auth/saml/acs", tags=["auth"], status_code=303, responses=ERRORS)
    async def saml_acs(request: Request) -> RedirectResponse:  # pyright: ignore[reportUnusedFunction]
        """The SAML POST binding for providers saved before each had its own address: a form with SAMLResponse and
        RelayState, posted by the provider's page."""
        return await _saml_post(request, None)

    @app.post("/v1/auth/saml/acs/{sp_id}", tags=["auth"], status_code=303, responses=ERRORS)
    async def saml_provider_acs(  # pyright: ignore[reportUnusedFunction]
        request: Request, sp_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
    ) -> RedirectResponse:
        """One provider's own consumer URL. A response that answers none of our requests (an app-portal tile) is
        checked, discarded, and the browser is sent to start a normal sign-in."""
        return await _saml_post(request, sp_id)

    @app.post("/v1/auth/sso/complete", tags=["auth"], response_model=Envelope[SessionOut], responses=ERRORS)
    async def sso_complete(body: SsoCompleteIn) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The one-time code from the callback and the starting browser's flow key, for a session."""
        return ok(_issued(await sso.complete(code=body.code, flow_key=body.flow_key, request_id=new_id("req"))))

    @app.post(
        "/v1/auth/step-up/sso/start",
        name="step_up_start",
        tags=["auth"],
        response_model=Envelope[SsoStarted],
        responses=ERRORS,
    )
    async def step_up_sso_start(  # pyright: ignore[reportUnusedFunction]
        body: StepUpSsoStartIn, token: Annotated[str, Depends(_bearer)]
    ) -> Any:
        """An SSO session's step-up: back to its own provider, which must ask for credentials again."""
        started = await sso.step_up_start(token, next_path=body.next)
        return ok({"redirectUrl": started.redirect_url, "flowKey": started.flow_key})

    @app.post(
        "/v1/auth/step-up/sso/complete",
        name="step_up_complete",
        tags=["auth"],
        response_model=Envelope[StepUpOut],
        responses=ERRORS,
    )
    async def step_up_sso_complete(  # pyright: ignore[reportUnusedFunction]
        body: SsoCompleteIn, token: Annotated[str, Depends(_bearer)]
    ) -> Any:
        issued = await sso.step_up_complete(token, code=body.code, flow_key=body.flow_key, request_id=new_id("req"))
        return ok({"token": issued.token, "expiresAt": issued.expires_at})

    @app.post("/v1/auth/sso/link/start", tags=["auth"], response_model=Envelope[SsoStarted], responses=ERRORS)
    async def sso_link_start(  # pyright: ignore[reportUnusedFunction]
        body: SsoLinkStartIn, token: Annotated[str, Depends(_bearer)]
    ) -> Any:
        """A signed-in person's round trip to their workspace's provider, to sign in with their account there. It
        needs this session's step-up, the provider asks for credentials again, and it must answer with the person's
        own email: 401 `step_up_required` without one."""
        started = await sso.link_start(token, step_up=body.step_up, next_path=body.next)
        return ok({"redirectUrl": started.redirect_url, "flowKey": started.flow_key})

    @app.delete("/v1/auth/sso/links/{provider_id}", tags=["auth"], status_code=204, responses=ERRORS)
    async def sso_unlink(  # pyright: ignore[reportUnusedFunction]
        provider_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")], token: Annotated[str, Depends(_bearer)]
    ) -> Response:
        """Removes the signed-in person's own link to this provider, audited, and ends the sessions it opened."""
        await sso.unlink_own(token, provider_id, request_id=new_id("req"))
        return Response(status_code=204)

    @app.get("/v1/auth/sso/links", tags=["auth"], response_model=Envelope[list[SsoLink]], responses=ERRORS)
    async def sso_links(token: Annotated[str, Depends(_bearer)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The company providers the signed-in person can link and whether they have; empty when their email's
        domain names none in their workspace."""
        return ok(await sso.links(token))

    @app.post("/v1/auth/sso/link/complete", tags=["auth"], response_model=Envelope[SsoLinked], responses=ERRORS)
    async def sso_link_complete(  # pyright: ignore[reportUnusedFunction]
        body: SsoCompleteIn, token: Annotated[str, Depends(_bearer)]
    ) -> Any:
        """Links the provider account the round trip answered with, for the session that started it; 409
        `already_linked` when that account is someone's or the person has one there already."""
        p = await sso.link_complete(token, code=body.code, flow_key=body.flow_key, request_id=new_id("req"))
        return ok({"providerId": p.id, "kind": p.kind})

    @app.post("/v1/auth/password/forgot", tags=["auth"], status_code=204, responses=ERRORS)
    async def forgot_password(body: ForgotIn) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Mails a reset link when the email can sign in by password; the answer is the same either way."""
        await passwords.forgot(body.email, request_id=new_id("req"))
        return Response(status_code=204)

    @app.post("/v1/auth/password/reset", tags=["auth"], status_code=204, responses=ERRORS)
    async def reset_password(body: ResetIn) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Sets the new password from a reset link, once, and ends every session the person had."""
        await passwords.reset(body.token, body.password, request_id=new_id("req"))
        return Response(status_code=204)

    team_store = TeamStore(store.db)
    people = Members(team_store, mail=sign.mail, console_url=sign.console_url, signin=signin_store)
    settings = Settings()
    lifecycle = WorkspaceLifecycle(
        LifecycleStore(store.db),
        TeamAdminStore(store.db),
        people,
        restore_days=settings.workspace_restore_days,
        team_delete_after_days=settings.team_delete_after_days,
    )
    if usage is None:
        agents = ServiceClient.for_settings(settings, service="platform", audience="agents", scopes=["workflows:view"])
        usage = AgentsUsage(agents)
    app.state.team_usage = usage

    async def claims_open(request: Request, token: Annotated[str, Depends(_bearer)]) -> Claims:
        """A live session's claims whatever the workspace's status: `/v1/me` and restore, which a closed workspace's
        owner still reaches. A GET writes no row, so it checks the session without recording it as seen."""
        return (await auth.session_of(token, seen=request.method != "GET"))[1]

    async def claims_of(request: Request, token: Annotated[str, Depends(_bearer)]) -> Claims:
        """A live session's claims in an active workspace; a closed one answers 403 `workspace_closed`."""
        claims = await claims_open(request, token)
        await lifecycle.open_or_refuse(str(claims["tenant_id"]))
        return claims

    async def acting(
        claims: Annotated[Claims, Depends(claims_of)],
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Actor:
        """The one team this request acts in (I1): chosen by X-Team-Id among the token's teams, never named in a
        body; with no header, the token's only team."""
        named: list[Any] = claims.get("team_ids") or []
        teams = [str(t) for t in named]
        if x_team_id is None:
            if len(teams) != 1:
                raise ValidationFailed("Choose a team with the X-Team-Id header.", code="team_required")
            x_team_id = teams[0]
        elif x_team_id not in teams:
            raise Forbidden("You are not a member of that team.", code="team_forbidden")
        note_caller(str(claims["tenant_id"]), x_team_id)
        return Actor(str(claims["tenant_id"]), x_team_id, str(claims["sub"]), new_id("req"))

    async def reading(
        claims: Annotated[Claims, Depends(claims_of)],
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Actor:
        """Where a read of a workspace-wide record (the roles) is decided: the team X-Team-Id names, else the token's
        only team, else every team (`*`), so a workspace admin with several teams reads without naming one."""
        team_ids: list[Any] = claims.get("team_ids") or []
        named = [str(t) for t in team_ids]
        if x_team_id is None and len(named) != 1:
            return Actor(str(claims["tenant_id"]), "*", str(claims["sub"]), new_id("req"))
        return await acting(claims, x_team_id)

    risk_projects = RiskProjects(store.db)
    risk_entries = RiskEntries(store.db)
    app.state.risk_source = risk_source_for(settings, risk_projects, risk_entries)
    install_risk_routes(
        app,
        acting,
        settings,
        people,
        projects=risk_projects,
        entries=risk_entries,
        policy_store=PolicyStore(store.db),
        audit=AuditReader(AuditLog(store.db), team_store, people),
    )
    install_jobs_routes(app, acting, settings, RoleStore(store.db))

    readers = services or ServiceAuth(
        audience="platform", verifiers=service_verifiers(settings, "platform"), scopes=settings.service_scopes
    )

    async def service_of(token: str) -> Any:
        """A service token's caller, refused with `workspace_closed` when it names a closed workspace."""
        svc = readers.resolve(token)
        await lifecycle.open_or_refuse(svc.tenant_id)
        return svc

    async def acting_as_person(
        request: Request,
        token: Annotated[str, Depends(_bearer)],
        x_team_id: Annotated[str | None, Header()] = None,
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> Actor:
        """`acting`, or tools-service's call for a person (a platform tool such as invite_people): its service token
        names the tenant and team, and the acting-for token this service signed for platform names the person, in
        that same tenant and team. The person's rights are read from the database by the route, never from either
        token, so the call can do only what the person may. 403 `acting_for_refused` for any other service, a missing
        or forged token, or one for another team or service."""
        if not readers.signs(token):
            return await acting(await claims_of(request, token), x_team_id)
        svc = await service_of(token)
        # Which service may call is the proof's: only tools-service may have one minted for this audience
        # (acting_for.AUDIENCES), and `act` must name the service token's own service.
        if not svc.team_id:
            raise acting_for_refused("the service token names no team")
        if not x_acting_for:
            raise acting_for_refused("the call names no person")
        try:
            claims = verify(x_acting_for, signer.verifier(PLATFORM_AUDIENCE))
        except TokenError as e:
            raise acting_for_refused("it does not verify") from e
        person = acting_person_of(claims, service=svc.sub, tenant_id=svc.tenant_id, team_id=svc.team_id)
        note_caller(svc.tenant_id, svc.team_id)
        return Actor(svc.tenant_id, svc.team_id, person.sub, new_id("req"))

    policy_store = PolicyStore(store.db)
    me_store = MeStore(store.db)

    async def everywhere(tenant: str, user: str) -> bool:
        return await RoleStore(store.db).workspace_admin(tenant, user, now=now_iso())

    @app.get("/v1/me", name="get", tags=["me"], response_model=Envelope[Me], responses=ERRORS)
    async def me(_: Tx, claims: Annotated[Claims, Depends(claims_open)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        tenant, user = str(claims["tenant_id"]), str(claims["sub"])
        found = await me_store.read(tenant, user)
        if found is None:
            raise Unauthorized("Sign in again.")
        teams = [*found.member_teams, *found.other_teams]
        return ok(
            {
                "user": {"id": found.user.id, "email": found.user.email, "name": found.user.name},
                # What the person may do in each team, as /v1/me/permissions answers it: the shell reads it here.
                "permissions": permissions_view(
                    user,
                    found.holdings,
                    found.grids,
                    security=found.security_team,
                    version=found.permission_version,
                    # Every team the person belongs to or is assigned in, as /v1/me/permissions answers.
                    teams=list(found.holdings.teams),
                ),
                "tenantId": tenant,
                "tenantName": found.tenant_name or None,
                # A workspace admin's other teams are theirs as admin, through their workspace role.
                "teams": [{"id": t.id, "name": t.name, "role": t.role or "admin"} for t in teams],
                "policies": found.policies,
                "securityTeamId": found.security_team,
                "workspace": lifecycle.state_of(found.workspace),
                "flags": settings.feature_flags.resolved(),
            }
        )

    @app.get("/v1/teams", name="list", tags=["teams"], response_model=Envelope[ListResult[TeamOut]], responses=ERRORS)
    async def list_teams(_: Tx, q: ListQuery, claims: Annotated[Claims, Depends(claims_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One page of the teams the caller may switch to, by name, on the shared list contract: their own, and every
        active team for a workspace admin. `search` matches the name; `ids` names exact teams, as the switcher labels
        the current one."""
        tenant, user = str(claims["tenant_id"]), str(claims["sub"])
        return ok(await team_store.teams_page(tenant, user, q, everywhere=await everywhere(tenant, user)))

    @app.get(
        "/v1/settings/members",
        name="list",
        tags=["members"],
        response_model=Envelope[ListResult[MemberOut]],
        responses=ERRORS,
    )
    async def list_members(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        role: Annotated[list[str] | None, Query()] = None,
        status: Annotated[list[Literal["active", "invited"]] | None, Query()] = None,
    ) -> Any:
        """The team's people and invites on the shared list contract: `role` and `status` filter and are counted,
        `search` matches name and email, oldest first (`sortBy` name, role, status, or teamId for the team's name).
        Every built-in role but Chat user reads the team's people. The filters are declared here so a bad value is
        refused; ListQuery reads the same keys as its filters."""
        del role, status
        await people.require_admin(actor, "access", "view")
        page = await team_store.member_page(actor.tenant_id, actor.team_id, q)
        joined = [str(m["user_id"]) for m in page["data"] if m["user_id"]]
        wide = await RoleStore(store.db).workspace_roles(actor.tenant_id, joined, now=now_iso())
        shown = [MemberRow.model_validate(m) for m in page["data"]]
        own = await team_store.admins_among(actor.tenant_id, [str(m.user_id) for m in shown if m.needs_invite])
        page["data"] = [
            m.model_dump(by_alias=True, exclude={"created_at"})
            | ({"needsInvite": False, "linksOwnSession": True} if m.user_id in own else {"linksOwnSession": False})
            | ({"invitedAt": m.created_at} if m.status == "invited" else {})
            | {"workspaceRoles": wide.get(str(m.user_id), [])}
            for m in shown
        ]
        return ok(page)

    @app.get(
        "/v1/settings/members/options",
        name="options",
        tags=["members"],
        response_model=Envelope[OptionsPage],
        responses=ERRORS,
    )
    async def member_options(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        search: str | None = None,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        ids: Annotated[list[str] | None, Query()] = None,
    ) -> Any:
        # A person deciding a task picks who it goes to; anyone who may decide reviews in the team may list its people.
        await people.require_admin(actor, "reviews", "decide", doing="pick from this team's people")
        offset, window = options_window(cursor, limit)
        rows = await team_store.people_options(
            actor.tenant_id, actor.team_id, search=search, ids=ids or [], offset=offset, limit=window
        )
        return ok(options_page([r.model_dump(by_alias=True) for r in rows], offset, limit))

    @app.post(
        "/v1/settings/members/invite",
        name="invite",
        tags=["members"],
        response_model=Envelope[InviteBulkOut],
        responses=ERRORS,
    )
    async def invite_members(_: Tx, body: InviteIn, actor: Annotated[Actor, Depends(acting_as_person)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """An invite for each person, its link's token returned this once. A member is skipped `already_member`, and a
        person already invited `already_invited`, whose link stays as it is; `renew` gives them this invite instead.
        An address outside the workspace's allowed domains is skipped `domain_not_allowed`, with an empty `id`."""
        return ok(await people.invite(actor, body.emails, body.role, renew=bool(body.renew)))

    @app.post(
        "/v1/settings/members/reinvite",
        name="reinvite",
        tags=["members"],
        response_model=Envelope[ReinviteBulkOut],
        responses=ERRORS,
    )
    async def reinvite_members(_: Tx, body: ReinviteIn, actor: Annotated[Actor, Depends(acting_as_person)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """A link invite for each member who `needsInvite`, every such member of the team when `ids` is omitted,
        mailed to the member's own address and never returned; the member stays active, others are skipped
        `not_affected`, admins `links_own_session`, an address outside the workspace's allowed domains
        `domain_not_allowed`. Signing in through the provider from it links them, once."""
        return ok(await people.reinvite(actor, body.ids))

    @app.post(
        "/v1/settings/members/unlink",
        name="unlink",
        tags=["members"],
        response_model=Envelope[BulkOut],
        responses=ERRORS,
    )
    async def unlink_members(_: Tx, body: DeleteIn, actor: Annotated[Actor, Depends(acting_as_person)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Removes each member's company sign-in links and ends the sessions they opened, audited; `not_linked` for a
        member with none."""
        return ok(await people.unlink(actor, body.ids))

    async def users_of(actor: Actor, member_ids: list[str]) -> list[str]:
        rows = await team_store.members(actor.tenant_id, actor.team_id, roles=[], statuses=[])
        return [m.user_id for m in rows if m.id in member_ids and m.user_id]

    @app.post("/v1/settings/members/role", tags=["members"], response_model=Envelope[BulkOut], responses=ERRORS)
    async def change_roles(_: Tx, body: RoleIn, actor: Annotated[Actor, Depends(acting_as_person)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The owner is never demoted here: 409 `owner_must_transfer`."""
        if body.role != ADMIN.id:
            await lifecycle.refuse_owner(actor.tenant_id, await users_of(actor, body.ids))
        return ok(await people.set_role(actor, body.ids, body.role))

    @app.post(
        "/v1/settings/members/delete",
        name="remove",
        tags=["members"],
        response_model=Envelope[BulkOut],
        responses=ERRORS,
    )
    async def remove_members(_: Tx, body: DeleteIn, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The owner is never removed here: 409 `owner_must_transfer`."""
        await lifecycle.refuse_owner(actor.tenant_id, await users_of(actor, body.ids))
        return ok(await people.remove(actor, body.ids))

    roles = Roles(RoleStore(store.db), install_account=install_account(settings))

    @app.get("/v1/roles", name="list", tags=["roles"], response_model=Envelope[ListResult[RoleOut]], responses=ERRORS)
    async def list_roles(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(reading)],
        builtin: Annotated[Literal["true", "false"] | None, Query()] = None,
        can_decide_reviews: Annotated[Literal["true", "false"] | None, Query(alias="canDecideReviews")] = None,
    ) -> Any:
        """The tenant's roles on the shared list contract, built-in first in their fixed order, then by name, searched
        on name, with how many permissions each grants and how many hold it. `builtin` keeps built-in or custom roles,
        `canDecideReviews` the roles that do or do not grant reviews.decide. Needs access.view in the acting team:
        403 `admin_required`. The filters are declared here so a bad value is refused; ListQuery reads the same keys
        as its filters."""
        del builtin, can_decide_reviews
        await people.require_admin(actor, "access", "view", doing="see the roles")
        return ok(await roles.list(actor.tenant_id, q))

    @app.get("/v1/roles/{role_id}", name="read", tags=["roles"], response_model=Envelope[RoleDetail], responses=ERRORS)
    async def read_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        claims: Annotated[Claims, Depends(claims_of)],
        acting_actor: Annotated[Actor, Depends(reading)],
    ) -> Any:
        """One role and its grid: every area and action in the catalogue, with the scope it grants or null, and
        whether the caller may change it (`canEdit`: a workspace admin, for any role but Admin, Owner and Security
        admin)."""
        await people.require_admin(acting_actor, "access", "view", doing="see the roles")
        role = await roles.get(str(claims["tenant_id"]), role_id)
        actor = Actor(str(claims["tenant_id"]), "*", str(claims["sub"]), new_id("req"))
        locked: str | None = None
        try:
            await people.require_admin(actor, "access", "manage")
        except Forbidden:
            locked = "A workspace admin changes roles."
        if role_id == ADMIN.id:
            locked = "Admin holds every permission in its team, so it is not edited."
        elif role_id in FIXED_ROLES:
            locked = "This role comes with the workspace's owner or the Security team's admins, so it is not edited."
        return ok(role | {"canEdit": locked is None, "lockedReason": locked})

    holder_store = HolderStore(store.db)

    async def reads_access(actor: Actor) -> None:
        """access.view where the request acts; a caller of several teams who names none (`*`) needs it in one of them.
        A Chat user holds it nowhere: 403 `admin_required`."""
        if actor.team_id != ANY_TEAM:
            await people.require_admin(actor, "access", "view")
            return
        p, access = await RoleStore(store.db).live(actor.tenant_id, actor.user_id)
        # `from_any_team`: the token-less caller acts in no team, so each of theirs is asked by name.
        team = next((t for t in p.team_ids if access.may(p, "access", "view", team=t, from_any_team=True)), ANY_TEAM)
        access.can(
            p,
            "access",
            "view",
            team=team,
            what="this team",
            code="admin_required",
            from_any_team=True,
            doing=DOING["access", "view"],
        )

    async def others_access(actor: Actor, person_id: str) -> None:
        """Another person's roles and grants are read with access.view; one's own need no cell."""
        if person_id != actor.user_id:
            await reads_access(actor)

    @app.get(
        "/v1/access/holders", name="holders", tags=["access"], response_model=Envelope[HoldersOut], responses=ERRORS
    )
    async def access_holders(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        area: Annotated[str, Query(max_length=32)],
        action: Annotated[str, Query(max_length=16)],
        actor: Annotated[Actor, Depends(acting)],
        claims: Annotated[Claims, Depends(claims_of)],
        team: Annotated[str | None, Query(max_length=64)] = None,
    ) -> Any:
        """Which roles grant `area.action` in a team (the Security team for its actions), and who holds them there
        other than the caller: what a "View only" notice names. The team is `team`, the record's, when the page shows
        another team's record, else the one the request acts in; a member of that team, or a workspace admin, may ask,
        holding access.view where the request acts (a Chat user does not: 403 `admin_required`)."""
        if not in_catalogue(area, action):
            raise ValidationFailed(f"{area}.{action} is not in the catalogue.", code="unknown_cell")
        await people.require_admin(actor, "access", "view")
        named: list[Any] = claims.get("team_ids") or []
        outside = team is not None and team not in [str(t) for t in named]
        if outside and not await everywhere(actor.tenant_id, actor.user_id):
            raise Forbidden("You are not a member of that team.", code="team_forbidden")
        security = await team_store.security_team_of(actor.tenant_id)
        team = security if (area, action) in SECURITY_TEAM_ACTIONS else team or actor.team_id
        if team is None:
            raise Conflict(
                "This workspace names no Security team; a workspace admin names it.", code="no_security_team"
            )
        found = await holder_store.holders(actor.tenant_id, team, area, action, excluding=actor.user_id)
        return ok({"teamId": team, **found.model_dump(by_alias=True)})

    @app.get("/v1/me/permissions", tags=["me"], response_model=Envelope[PermissionsOut], responses=ERRORS)
    async def my_permissions(_: Tx, claims: Annotated[Claims, Depends(claims_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """What the caller may do in each of their teams, and the roles that grant each action."""
        return ok(await roles.of_me(str(claims["tenant_id"]), str(claims["sub"])))

    checker = AccessCheck(RoleStore(store.db), team_store, store, policy_store, people, holder_store)
    install_risk_decision_route(
        app, settings, _bearer, readers.signs, service_of, assessments=RiskAssessments(store.db), checker=checker
    )

    @app.get("/v1/me/why", tags=["me"], response_model=Envelope[WhyOut], responses=ERRORS)
    async def why_not(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        area: Annotated[str, Query(max_length=32)],
        action: Annotated[str, Query(max_length=16)],
        actor: Annotated[Actor, Depends(acting)],
    ) -> Any:
        """Whether the caller may take `area.action` in the team they act in, and if not why, which roles grant it
        and who in the team can give roles: the reason a locked button gives."""
        if not in_catalogue(area, action):
            raise ValidationFailed(f"{area}.{action} is not in the catalogue.", code="unknown_cell")
        return ok(await checker.why(actor, area, action))

    @app.post(
        "/v1/access/check", name="check", tags=["access"], response_model=Envelope[AccessCheckOut], responses=ERRORS
    )
    async def check_access(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        request: Request,
        body: AccessCheckIn,
        token: Annotated[str, Depends(_bearer)],
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Any:
        """Whether a person may take `area.action` in the team the request acts in, by the same `can()` the
        services run with the workspace's policies: allowed with the granting roles, or refused with the reason. A
        person caller needs access.view there and each check is audited as access.check. A service token needs the
        `access:view` scope and a team, and names the person by `email`: tools-service asks whether an asker may
        decide their own request at the moment it is decided."""
        if not in_catalogue(body.area, body.action):
            raise ValidationFailed(f"{body.area}.{body.action} is not in the catalogue.", code="unknown_cell")
        if readers.signs(token):
            svc = await service_of(token)
            if "access:view" not in svc.scopes:
                raise Forbidden("This service token does not hold the access:view scope.", code="scope_required")
            if svc.team_id is None or body.email is None:
                raise ValidationFailed(
                    "A service checks one person by email in its token's team.", code="team_required"
                )
            return ok(
                await checker.for_service(
                    svc.tenant_id, svc.team_id, body.email, body.area, body.action, requested_by=body.requested_by
                )
            )
        if body.person_id is None:
            raise ValidationFailed("Give the person's id.", code="person_required")
        actor = await acting_as_person(request, token, x_team_id)
        return ok(
            await checker.check(
                actor, body.person_id, body.area, body.action, owner=body.owner, requested_by=body.requested_by
            )
        )

    @app.get(
        "/v1/people/{person_id}/permissions",
        tags=["people"],
        response_model=Envelope[PermissionsOut],
        responses=ERRORS,
    )
    async def person_permissions(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        person_id: Annotated[str, Path(pattern=RECORD_ID)],
        claims: Annotated[Claims, Depends(claims_of)],
        actor: Annotated[Actor, Depends(reading)],
    ) -> Any:
        """What a person may do in the teams they share with the caller, with their name and address; 404 when they
        share none. Another person's needs access.view where the request acts (a Chat user reads only their own)."""
        await others_access(actor, person_id)
        tenant = str(claims["tenant_id"])
        view = await roles.of_person(tenant, str(claims["sub"]), person_id)
        who = await store.user(tenant, person_id)
        return ok(view | ({"name": who.name, "email": who.email} if who else {}))

    notices = SecurityNotices(signin_store, holder_store, WorkspaceStore(store.db), sign.mail, sign.console_url)

    async def tell_security(tenant_id: str, target: str, subject: str, body: str) -> None:
        await notices.tell(
            tenant_id, action="signin.break_glass_told", target=target, subject=subject, body=body, once=new_id("bg")
        )

    break_glass = BreakGlass(signin_store, holder_store, WorkspaceStore(store.db), policy_store, people, tell_security)
    passwords.break_glass = break_glass
    signin_settings = SignInSettings(
        signin_store,
        people,
        signin_secrets,
        sign.dns,
        sp_key_set=sign.saml_sp_key is not None,
        public_url=sign.public_url,
        console_url=sign.console_url,
        metadata=ProviderMetadata(signin_store, sso.guarded_get),
        break_glass=break_glass,
    )

    @app.get(
        "/v1/settings/sign-in/providers",
        name="list",
        tags=["sign-in-providers"],
        response_model=Envelope[list[ProviderOut]],
        responses=ERRORS,
    )
    async def list_signin_providers(_: Tx, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The workspace's sign-in providers; Security team admins only."""
        return ok(await signin_settings.list(actor))

    @app.post(
        "/v1/settings/sign-in/providers/metadata",
        name="read_metadata",
        tags=["sign-in-providers"],
        response_model=Envelope[MetadataOut],
        responses=ERRORS,
    )
    async def read_signin_metadata(  # pyright: ignore[reportUnusedFunction]
        body: MetadataIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """What an identity provider's metadata says (entity id, sign-in URL, certificates and their dates), read from
        its URL or file; saves nothing. Security team admins only."""
        return ok(await signin_settings.read_metadata(actor, url=body.url, xml=body.xml))

    @app.post(
        "/v1/settings/sign-in/providers/{provider_id}/refresh",
        name="refresh",
        tags=["sign-in-providers"],
        response_model=Envelope[ProviderOut],
        responses=ERRORS,
    )
    async def refresh_signin_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Reads the provider's metadata URL now and adds its new certificates for the same entity id."""
        return ok(await signin_settings.refresh(actor, provider_id))

    @app.put(
        "/v1/settings/sign-in/providers/{provider_id}",
        name="save",
        tags=["sign-in-providers"],
        response_model=Envelope[ProviderOut],
        responses=ERRORS,
    )
    async def save_signin_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: ProviderIn,
        actor: Annotated[Actor, Depends(acting)],
    ) -> Any:
        """Creates or replaces a provider by id, with its domains and first sign-in team; Security team admins only."""
        return ok(await signin_settings.save(actor, provider_id, body.model_dump(by_alias=True)))

    @app.get(
        "/v1/settings/sign-in/secret-names",
        name="list_secret_names",
        tags=["sign-in-providers"],
        response_model=Envelope[list[str]],
        responses=ERRORS,
    )
    async def list_signin_secret_names(_: Tx, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The names an OIDC provider may give as `clientSecretRef`: the workspace's saved secrets, never the values."""
        return ok(await signin_settings.secret_names(actor))

    @app.get(
        "/v1/settings/sign-in/secrets",
        name="list_secrets",
        tags=["sign-in-providers"],
        response_model=Envelope[list[SignInSecretOut]],
        responses=ERRORS,
    )
    async def list_signin_secrets(_: Tx, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The workspace's sign-in secrets with who saved each and when, never a value; Security team admins read."""
        return ok(await signin_settings.secrets_listed(actor))

    @app.put(
        "/v1/settings/sign-in/secrets/{name}",
        name="save_secret",
        tags=["sign-in-providers"],
        response_model=Envelope[SignInSecretOut],
        responses=ERRORS,
    )
    async def save_signin_secret(  # pyright: ignore[reportUnusedFunction]
        name: Annotated[str, Path(max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")],
        body: SignInSecretIn,
        actor: Annotated[Actor, Depends(acting)],
    ) -> Any:
        """Creates or replaces a secret a sign-in provider names as `clientSecretRef`, sealed and never returned;
        Security team admins only, audited."""
        return ok(await signin_settings.save_secret(actor, name, body.value.get_secret_value()))

    @app.delete(
        "/v1/settings/sign-in/secrets/{name}",
        name="delete_secret",
        tags=["sign-in-providers"],
        status_code=204,
        responses=ERRORS,
    )
    async def delete_signin_secret(  # pyright: ignore[reportUnusedFunction]
        name: Annotated[str, Path(max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")],
        actor: Annotated[Actor, Depends(acting)],
    ) -> Response:
        """409 `secret_in_use` while a provider names it; Security team admins only, audited."""
        await signin_settings.delete_secret(actor, name)
        return Response(status_code=204)

    @app.post(
        "/v1/settings/sign-in/domains/{domain}/verify",
        name="verify_domain",
        tags=["sign-in-providers"],
        response_model=Envelope[ProviderOut],
        responses=ERRORS,
    )
    async def verify_signin_domain(  # pyright: ignore[reportUnusedFunction]
        domain: Annotated[str, Path(max_length=253, pattern=DOMAIN)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Checks the domain's TXT record and, when it holds the claim's value, lets the domain route sign-in; returns
        its provider. 422 `domain_unverified` with what DNS held, 409 `domain_taken` when another workspace has it."""
        return ok(await signin_settings.verify_domain(actor, domain.lower()))

    # ── Assistants at a team's MCP address: this service is their authorization server (ops_platform.oauth) ──

    authorizer = Authorizer(store, auth, policy_store, sign.mcp_url, sign.console_url)
    clients = Clients(store)
    tokens = Tokens(store, auth, sign.public_url)

    @app.exception_handler(OAuthError)
    async def oauth_refusal(_: Request, e: OAuthError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse(
            {"error": e.error, "error_description": e.description},
            status_code=e.status,
            headers={"Cache-Control": "no-store", **e.headers},
        )

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    async def oauth_server_metadata() -> Any:  # pyright: ignore[reportUnusedFunction]
        return server_metadata(sign.public_url)

    @app.post("/oauth/register", status_code=201, include_in_schema=False)
    async def oauth_register(request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
        # Body that is not JSON and JSON that is not an object are refused alike.
        try:
            body = narrow.an_object(await request.json(), "the registration")
        except ValueError:
            raise OAuthError("invalid_client_metadata", "Send the registration as a JSON object.") from None
        address = client_address(request, sign.trusted_proxies)
        return JSONResponse(
            await clients.register(body, address=address),
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/oauth/authorize", include_in_schema=False)
    async def oauth_authorize(request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
        address = client_address(request, sign.trusted_proxies)
        return RedirectResponse(await authorizer.start(dict(request.query_params), address=address), status_code=303)

    @app.post("/oauth/token", include_in_schema=False)
    async def oauth_token(request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}
        issued = await tokens.exchange(form, request_id=new_id("req"))
        return JSONResponse(issued, headers={"Cache-Control": "no-store"})

    oauth_errors = {**ERRORS, 400: {"model": OAuthErrorOut, "description": "The request was refused"}}

    @app.get(
        "/v1/oauth/consent", name="consent", tags=["oauth"], response_model=Envelope[ConsentOut], responses=oauth_errors
    )
    async def oauth_consent(  # pyright: ignore[reportUnusedFunction]
        _: Tx, request: Request, claims: Annotated[Claims, Depends(claims_of)]
    ) -> Any:
        """What the consent page shows for an assistant's request: the assistant, the team its address names, the
        host the browser returns to and how long the connection lasts. 403 `team_forbidden` for a person outside the
        team."""
        return ok(await authorizer.show(claims, dict(request.query_params)))

    @app.post(
        "/v1/oauth/consent",
        name="decide",
        tags=["oauth"],
        response_model=Envelope[ConsentDecided],
        responses=oauth_errors,
    )
    async def oauth_decide(  # pyright: ignore[reportUnusedFunction]
        body: ConsentIn, claims: Annotated[Claims, Depends(claims_of)]
    ) -> Any:
        """The person's answer. Allow opens a grant and returns where to send the browser, with a single-use code;
        Deny sends it back with `access_denied`."""
        q = body.model_dump(exclude={"decision"}, exclude_none=True)
        return ok(await authorizer.decide(claims, q, allow=body.decision == "allow", request_id=new_id("req")))

    @app.get(
        "/v1/oauth/grants",
        name="grants_list",
        tags=["oauth"],
        response_model=Envelope[list[GrantOut]],
        responses=ERRORS,
    )
    async def oauth_grants(_: Tx, claims: Annotated[Claims, Depends(claims_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The assistants the signed-in person has connected, newest first."""
        found = await store.grants_of(str(claims["tenant_id"]), str(claims["sub"]), now=iso())
        return ok([g.model_dump(by_alias=True) for g in found])

    @app.delete("/v1/oauth/grants/{grant_id}", name="disconnect", tags=["oauth"], status_code=204, responses=ERRORS)
    async def oauth_disconnect(  # pyright: ignore[reportUnusedFunction]
        grant_id: Annotated[str, Path(pattern=RECORD_ID)], claims: Annotated[Claims, Depends(claims_of)]
    ) -> Response:
        """Ends one of the person's own connections; the assistant cannot renew."""
        grant = await store.grant(SessionRef(str(claims["tenant_id"]), str(claims["sub"]), grant_id))
        if grant is None or grant.user_id != str(claims["sub"]):
            raise NotFound("No such connection.")
        await store.end_grant(grant, at=iso(), by="person", actor=str(claims["sub"]), request_id=new_id("req"))
        return Response(status_code=204)

    policies = Policies(
        policy_store,
        people,
        guards={REQUIRED: break_glass.guard_policy, CORPUS_KEY: refuse_generic_write},
        risk_area=lambda: settings.feature_flags.on("risk_area"),
    )

    @app.get("/v1/policies", name="list", tags=["policies"], response_model=Envelope[list[PolicyOut]], responses=ERRORS)
    async def list_policies(_: Tx, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Every policy with its value and open default; whoever holds access.view where the request acts reads them
        (every membership role but Chat user: 403 `admin_required`)."""
        await people.require_admin(actor, "access", "view", doing="see this workspace's policies")
        return ok(await policies.list(actor))

    @app.get("/v1/policies/{key}", tags=["policies"], response_model=Envelope[PolicyOut], responses=ERRORS)
    async def get_policy(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        request: Request,
        key: Annotated[str, Path(max_length=64)],
        token: Annotated[str, Depends(_bearer)],
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Any:
        """One policy of the workspace. A person needs access.view where the request acts; a service token needs the
        `settings:view` scope and reads its own tenant's value, as a background job with no person does (the
        memory sweep). 400 `policy_value` for a key the catalogue does not hold."""
        if readers.signs(token):
            svc = await service_of(token)
            if "settings:view" not in svc.scopes:
                raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
            rows = await policies.for_tenant(svc.tenant_id)
        else:
            actor = await acting(await claims_of(request, token), x_team_id)
            await people.require_admin(actor, "access", "view", doing="see this workspace's policies")
            rows = await policies.list(actor)
        row = next((r for r in rows if r["key"] == key), None)
        if row is None:
            raise ValidationFailed(f"{key} is not a policy", code="policy_value")
        return ok(row)

    @app.get("/v1/team-names", name="names", tags=["teams"], response_model=Envelope[list[TeamName]], responses=ERRORS)
    async def team_names(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        request: Request,
        token: Annotated[str, Depends(_bearer)],
        ids: Annotated[list[str], Query(min_length=1, max_length=IDS_MAX)],
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Any:
        """The display names of the teams `ids` names, so a page showing another team's record names its team. A
        person needs access.view where the request acts (no console screen calls it, a Chat user's none); a service
        token needs the `settings:view` scope and reads its own tenant's."""
        if readers.signs(token):
            svc = await service_of(token)
            if "settings:view" not in svc.scopes:
                raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
            tenant = svc.tenant_id
        else:
            actor = await reading(await claims_of(request, token), x_team_id)
            await reads_access(actor)
            tenant = actor.tenant_id
        return ok([t.model_dump(by_alias=True) for t in await team_store.names(tenant, ids)])

    @app.get(
        "/v1/people-names", name="names", tags=["people"], response_model=Envelope[list[PersonName]], responses=ERRORS
    )
    async def people_names(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        request: Request,
        token: Annotated[str, Depends(_bearer)],
        emails: Annotated[list[str] | None, Query(max_length=IDS_MAX)] = None,
        ids: Annotated[list[str] | None, Query(max_length=IDS_MAX)] = None,
        x_team_id: Annotated[str | None, Header()] = None,
    ) -> Any:
        """The display names of the people `emails` and `ids` (user ids) name, so a list naming who did something
        shows a name rather than an address or an id. A person needs access.view where the request acts (no console
        screen calls it, a Chat user's none); a service token needs the `settings:view` scope."""
        if not emails and not ids:
            raise ValidationFailed("Name at least one email or id.", code="people_required")
        if readers.signs(token):
            svc = await service_of(token)
            if "settings:view" not in svc.scopes:
                raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
            tenant = svc.tenant_id
        else:
            actor = await reading(await claims_of(request, token), x_team_id)
            await reads_access(actor)
            tenant = actor.tenant_id
        return ok([p.model_dump(by_alias=True) for p in await team_store.people_names(tenant, emails or [], ids)])

    @app.get(
        "/v1/team-people",
        name="people",
        tags=["teams"],
        response_model=Envelope[TeamPeople],
        responses=ERRORS,
        openapi_extra={PUBLIC_MARK: "internal"},
    )
    async def team_people(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        token: Annotated[str, Depends(_bearer)],
        team_id: Annotated[str, Query(alias="teamId", min_length=1, max_length=64)],
        emails: Annotated[list[str] | None, Query(max_length=IDS_MAX)] = None,
    ) -> Any:
        """Which of the people `emails` names (any case) are active members of the team, each with their name, role and
        whether they are a team admin, and every admin of the team, so a service can say who may be named on a team's
        record. Service tokens only, with the `settings:view` scope, reading their own tenant's: 403 `scope_required`
        for any other caller."""
        svc = await service_of(token) if readers.signs(token) else None
        if svc is None or "settings:view" not in svc.scopes:
            raise Forbidden(
                "Only a service token holding the settings:view scope reads a team's people.", code="scope_required"
            )
        found = await team_store.team_people(svc.tenant_id, team_id, emails or [])
        return ok(found.model_dump(by_alias=True))

    @app.put("/v1/policies/{key}", tags=["policies"], response_model=Envelope[PolicyOut], responses=ERRORS)
    async def set_policy(  # pyright: ignore[reportUnusedFunction]
        _: Tx, key: Annotated[str, Path(max_length=64)], body: PolicyIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Sets one policy for the workspace, audited, and moves the permission version so tokens refresh; who holds
        settings.manage in the acting team. 400 `policy_value` for a key or value the catalogue does not take."""
        return ok(await policies.set(actor, key, body.value))

    @app.delete(
        "/v1/settings/sign-in/providers/{provider_id}",
        name="delete",
        tags=["sign-in-providers"],
        status_code=204,
        responses=ERRORS,
    )
    async def delete_signin_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Response:
        await signin_settings.delete(actor, provider_id)
        return Response(status_code=204)

    @app.post(
        "/v1/settings/sign-in/providers/{provider_id}/test",
        name="test",
        tags=["sign-in-providers"],
        response_model=Envelope[SignInTestStartOut],
        responses=ERRORS,
    )
    async def test_signin_provider(  # pyright: ignore[reportUnusedFunction]
        provider_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Starts a test sign-in: the admin signs in at the provider as themself, in a new tab, and the result is read
        from `GET /v1/settings/sign-in/test-results/{flowId}`. Runs while the provider is off; signs nobody in."""
        await people.require_admin(actor, "settings", "manage", doing="test how people sign in")
        started = await sso.start_test(actor.tenant_id, provider_id, user_id=actor.user_id)
        return ok({"redirectUrl": started.redirect_url, "flowId": started.flow_id})

    @app.get(
        "/v1/settings/sign-in/test-results/{flow_id}",
        name="test_result",
        tags=["sign-in-providers"],
        response_model=Envelope[SignInTestOut],
        responses=ERRORS,
    )
    async def signin_test_result(  # pyright: ignore[reportUnusedFunction]
        _: Tx, flow_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """What a test sign-in got back: email, name and groups, or the check that failed. 404 to anyone but the admin
        who started it."""
        await people.require_admin(actor, "settings", "manage", doing="test how people sign in")
        result = await signin_store.test_result(actor.tenant_id, flow_id, actor.user_id)
        if result is None:
            raise NotFound("sign-in test")
        return ok(result)

    @app.get(
        "/v1/settings/sign-in/break-glass",
        tags=["sign-in-providers"],
        response_model=Envelope[list[BreakGlassOut]],
        responses=ERRORS,
    )
    async def list_break_glass(_: Tx, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The Security admins who may sign in by password while company sign-in is required."""
        return ok([p.model_dump(by_alias=True) for p in await break_glass.list(actor)])

    @app.put(
        "/v1/settings/sign-in/break-glass/{user_id}",
        tags=["sign-in-providers"],
        response_model=Envelope[list[BreakGlassOut]],
        responses=ERRORS,
    )
    async def add_break_glass(  # pyright: ignore[reportUnusedFunction]
        user_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Adds a Security admin to the list (at most three); 422 `break_glass_not_security_admin`,
        `break_glass_full`. Returns the list."""
        return ok([p.model_dump(by_alias=True) for p in await break_glass.add(actor, user_id)])

    @app.delete(
        "/v1/settings/sign-in/break-glass/{user_id}",
        tags=["sign-in-providers"],
        response_model=Envelope[list[BreakGlassOut]],
        responses=ERRORS,
    )
    async def remove_break_glass(  # pyright: ignore[reportUnusedFunction]
        user_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Takes a person off the list; 409 `break_glass_last` while company sign-in is required. Returns the list."""
        return ok([p.model_dump(by_alias=True) for p in await break_glass.remove(actor, user_id)])

    team_admin = TeamAdmin(
        TeamAdminStore(store.db),
        people,
        WorkspaceStore(store.db),
    )

    async def on_workspace(claims: Annotated[Claims, Depends(claims_of)]) -> Actor:
        """A workspace route acts on the workspace, not one team: no X-Team-Id, rights read in every team (`*`)."""
        return Actor(str(claims["tenant_id"]), "*", str(claims["sub"]), new_id("req"))

    @app.put(
        "/v1/roles/{role_id}/permissions",
        name="edit",
        tags=["roles"],
        response_model=Envelope[RoleDetail],
        responses=ERRORS,
    )
    async def edit_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: RoleCellsIn,
        actor: Annotated[Actor, Depends(on_workspace)],
    ) -> Any:
        """Sets a role's cells, built-in or custom; every service decides from them once the holders' tokens refresh.
        A workspace admin's (access.manage in every team): roles apply in every team. Audited; 409
        `admin_holds_every_cell` for Admin, 409 `role_set_by_rule` for Owner and Security admin, 400 `owner_only` for
        workspace.manage on another built-in role, 400 `builtin_role_empty` for an empty list on a built-in role (reset
        it instead), 400 `unknown_cell` for a cell outside the catalogue."""
        await people.require_admin(actor, "access", "manage", doing="change a role")
        cells: list[Grant] = [(c.area, c.action, c.scope) for c in body.permissions]
        edited = await roles.edit(actor.tenant_id, role_id, cells, by=actor.user_id, request_id=actor.request_id)
        return ok(edited | {"canEdit": True})

    @app.post(
        "/v1/roles",
        name="create",
        tags=["roles"],
        status_code=201,
        response_model=Envelope[RoleCreatedOut],
        responses=ERRORS,
    )
    async def create_role(_: Tx, body: RoleCreateIn, actor: Annotated[Actor, Depends(on_workspace)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """A custom role, from scratch (`permissions`) or as a copy of another (`copyOf`), less the cells a custom role
        may not hold: secrets, egress and Security-team ones (400 `not_for_custom_roles` when given; named in
        `leftOut` when copied). A workspace admin's (access.manage); audited; 409 `name_taken`."""
        await people.require_admin(actor, "access", "manage", doing="create a role")
        cells: list[Grant] | None = (
            [(c.area, c.action, c.scope) for c in body.permissions] if body.permissions is not None else None
        )
        made = await roles.create(
            actor.tenant_id,
            name=body.name.strip(),
            description=body.description.strip(),
            copy_of=body.copy_of,
            cells=cells,
            by=actor.user_id,
            request_id=actor.request_id,
        )
        return ok(made | {"canEdit": True}, status=201)

    @app.patch(
        "/v1/roles/{role_id}", name="rename", tags=["roles"], response_model=Envelope[RoleDetail], responses=ERRORS
    )
    async def rename_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: RolePatchIn,
        actor: Annotated[Actor, Depends(on_workspace)],
    ) -> Any:
        """A custom role's name and description; a built-in role keeps its own (409 `builtin_role`). Audited."""
        await people.require_admin(actor, "access", "manage", doing="rename a role")
        description = body.description.strip() if body.description is not None else None
        renamed = await roles.rename(
            actor.tenant_id,
            role_id,
            name=body.name.strip(),
            description=description,
            by=actor.user_id,
            request_id=actor.request_id,
        )
        return ok(renamed | {"canEdit": True})

    @app.get(
        "/v1/roles/{role_id}/holders",
        name="holders",
        tags=["roles"],
        response_model=Envelope[ListResult[RoleHolderOut]],
        responses=ERRORS,
    )
    async def role_holders(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        actor: Annotated[Actor, Depends(on_workspace)],
    ) -> Any:
        """Who holds the role and in which team, on the shared list contract by name, searched on name and email:
        what deleting it would take from them. A workspace admin's."""
        await people.require_admin(actor, "access", "view", doing="see who holds a role")
        return ok(await roles.store.holders(actor.tenant_id, role_id, q))

    @app.get(
        "/v1/roles/{role_id}/holder-options",
        name="holder_options",
        tags=["roles"],
        response_model=Envelope[OptionsPage],
        responses=ERRORS,
    )
    async def role_holder_options(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        actor: Annotated[Actor, Depends(acting)],
        *,
        search: str | None = None,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        ids: Annotated[list[str] | None, Query()] = None,
    ) -> Any:
        """Who the role can be given to in the team the request acts in: its active people and the workspace's groups,
        one searched list by name; each value is `person:<user id>` or `group:<group id>`. Whoever may give roles there
        (access.manage)."""
        await people.require_admin(actor, "access", "manage", doing="give a role")
        offset, window = options_window(cursor, limit)
        rows = await roles.store.holder_options(
            actor.tenant_id, actor.team_id, search=search, ids=ids or [], offset=offset, limit=window
        )
        return ok(options_page(rows, offset, limit))

    @app.post(
        "/v1/roles/{role_id}/holders",
        name="give_to_holder",
        tags=["roles"],
        status_code=201,
        response_model=Envelope[RoleHolderOut],
        responses=ERRORS,
    )
    async def give_role_to_holder(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: RoleHolderIn,
        actor: Annotated[Actor, Depends(acting)],
    ) -> Any:
        """Gives a custom role to a person or a group in the team the request acts in: an admin of that team or a
        workspace admin (access.manage there). Audited as `role.grant`; applies on each holder's next request."""
        await people.require_admin(actor, "access", "manage", doing="give a role")
        given = await roles.give(
            actor.tenant_id, role_id, body.kind, body.id, actor.team_id, by=actor.user_id, request_id=actor.request_id
        )
        return ok(given, status=201)

    @app.get(
        "/v1/people/{person_id}/role-grants",
        tags=["people"],
        response_model=Envelope[ListResult[RoleGrantOut]],
        responses=ERRORS,
    )
    async def person_role_grants(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        person_id: Annotated[str, Path(pattern=RECORD_ID)],
        claims: Annotated[Claims, Depends(claims_of)],
        actor: Annotated[Actor, Depends(reading)],
    ) -> Any:
        """The custom roles given to a person on their own, each with its team, on the shared list contract by role
        name, searched on it; read by whoever shares a team with them, as their permissions are (404 otherwise), and
        holds access.view where the request acts when it is another person (a Chat user reads only their own)."""
        await others_access(actor, person_id)
        tenant = str(claims["tenant_id"])
        await roles.of_person(tenant, str(claims["sub"]), person_id)
        return ok(await roles.store.grants_of(tenant, person_id, q))

    @app.post(
        "/v1/people/{person_id}/role-grants",
        tags=["people"],
        status_code=201,
        response_model=Envelope[RoleGrantOut],
        responses=ERRORS,
    )
    async def give_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        person_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: RoleGrantIn,
        actor: Annotated[Actor, Depends(acting)],
    ) -> Any:
        """Gives a person a custom role in the team the request acts in, one of theirs: an admin of that team or a
        workspace admin (access.manage there). Audited; applies on their next request."""
        await people.require_admin(actor, "access", "manage", doing="give a role")
        given = await roles.grant(
            actor.tenant_id, person_id, body.role_id, actor.team_id, by=actor.user_id, request_id=actor.request_id
        )
        return ok(given, status=201)

    @app.delete("/v1/people/{person_id}/role-grants/{grant_id}", tags=["people"], status_code=204, responses=ERRORS)
    async def take_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        person_id: Annotated[str, Path(pattern=RECORD_ID)],
        grant_id: Annotated[str, Path(pattern=RECORD_ID)],
        claims: Annotated[Claims, Depends(claims_of)],
    ) -> Response:
        """Takes a given role away: an admin of its team or a workspace admin. Audited."""
        tenant = str(claims["tenant_id"])
        row = await roles.store.grant_row(tenant, grant_id)
        if row is None or row.subject_id != person_id:
            raise NotFound("No such role given to this person.")
        actor = Actor(tenant, row.team_id, str(claims["sub"]), new_id("req"))
        await people.require_admin(actor, "access", "manage", doing="take a role away")
        await roles.store.ungrant(tenant, grant_id, by=actor.user_id, request_id=actor.request_id)
        return Response(status_code=204)

    @app.delete("/v1/roles/{role_id}", name="delete", tags=["roles"], status_code=204, responses=ERRORS)
    async def delete_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        role_id: Annotated[str, Path(pattern=RECORD_ID)],
        actor: Annotated[Actor, Depends(on_workspace)],
        move_to: Annotated[str | None, Query(alias="moveTo", pattern=RECORD_ID)] = None,
    ) -> Response:
        """Deletes a custom role. While anyone holds it, 409 `role_in_use` names them, unless `moveTo` names the role
        their assignments move to. A built-in role is not deleted (409 `builtin_role`). Audited."""
        await people.require_admin(actor, "access", "manage", doing="delete a role")
        await roles.delete(actor.tenant_id, role_id, move_to=move_to, by=actor.user_id, request_id=actor.request_id)
        return Response(status_code=204)

    @app.post(
        "/v1/roles/{role_id}/reset", name="reset", tags=["roles"], response_model=Envelope[RoleDetail], responses=ERRORS
    )
    async def reset_role(  # pyright: ignore[reportUnusedFunction]
        _: Tx, role_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        """Reset to default: a built-in role's cells back to the ones it ships with. Audited; 400 `not_builtin`."""
        await people.require_admin(actor, "access", "manage", doing="reset a role")
        return ok(
            (await roles.reset(actor.tenant_id, role_id, by=actor.user_id, request_id=actor.request_id))
            | {"canEdit": True}
        )

    @app.get(
        "/v1/settings/teams",
        name="list_workspace",
        tags=["teams"],
        response_model=Envelope[ListResult[WorkspaceTeamOut]],
        responses=ERRORS,
    )
    async def list_workspace_teams(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(on_workspace)],
        status: Annotated[list[Literal["active", "archived"]] | None, Query()] = None,
    ) -> Any:
        """Every team of the workspace with its member and admin counts on the shared list contract, by name, searched
        on name; `status` keeps active or archived teams. Workspace admins (`access.view` in every team) only."""
        return ok(await team_admin.every(actor, q, statuses=list(status or [])))

    @app.post(
        "/v1/settings/teams",
        name="create",
        tags=["teams"],
        status_code=201,
        response_model=Envelope[WorkspaceTeamOut],
        responses=ERRORS,
    )
    async def create_team(_: Tx, body: TeamIn, actor: Annotated[Actor, Depends(on_workspace)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """A new team with its first admin; workspace admins (`access.manage` in every team) only. A name the
        workspace already uses, in any case, is 409, so a retried create never makes a second team."""
        return ok(await team_admin.create(actor, body.name, body.admin), status=201)

    @app.get(
        "/v1/settings/workspace-teams",
        name="read_workspace",
        tags=["teams"],
        response_model=Envelope[WorkspaceTeamsOut],
        responses=ERRORS,
    )
    async def read_workspace_teams(_: Tx, request: Request, token: Annotated[str, Depends(_bearer)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The workspace's security team and the team new people join when nothing else names one. A workspace
        admin reads them; a service token needs the `settings:view` scope and reads its own tenant's."""
        if readers.signs(token):
            svc = await service_of(token)
            if "settings:view" not in svc.scopes:
                raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
            return ok(await team_admin.workspace_teams_of(svc.tenant_id))
        return ok(await team_admin.workspace_teams(await on_workspace(await claims_of(request, token))))

    @app.get(
        "/v1/workspace/people-count",
        name="people_count",
        tags=["workspace"],
        response_model=Envelope[PeopleCountOut],
        responses=ERRORS,
    )
    async def workspace_people_count(_: Tx, token: Annotated[str, Depends(_bearer)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """How many people the workspace has, each counted once, for tools-service to tell a one-person workspace,
        which meets no security step until a second person joins (securityStepsAlways turns them on sooner). Service
        tokens only, with the `settings:view` scope, reading their own tenant's."""
        svc = await service_of(token)
        if "settings:view" not in svc.scopes:
            raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
        return ok(PeopleCountOut(count=await team_store.people_count(svc.tenant_id)).model_dump(by_alias=True))

    @app.put(
        "/v1/settings/workspace-teams",
        name="set_workspace",
        tags=["teams"],
        response_model=Envelope[WorkspaceTeamsOut],
        responses=ERRORS,
    )
    async def set_workspace_teams(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: WorkspaceTeamsIn, actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        """Workspace admins only. Moving the security team moves Security admin with it, at once."""
        return ok(await team_admin.set_workspace_teams(actor, body.security_team, body.default_team))

    @app.patch(
        "/v1/settings/workspace",
        name="rename",
        tags=["workspace"],
        response_model=Envelope[WorkspaceNameOut],
        responses=ERRORS,
    )
    async def rename_workspace(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: WorkspaceRenameIn, actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        """Names the workspace (the console's header and switcher read it from `/v1/me`); workspace admins only."""
        return ok(await team_admin.rename_workspace(actor, body.name))

    @app.patch(
        "/v1/settings/teams/{team_id}",
        name="rename",
        tags=["teams"],
        response_model=Envelope[WorkspaceTeamOut],
        responses=ERRORS,
    )
    async def rename_team(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        team_id: Annotated[str, Path(pattern=RECORD_ID)],
        body: TeamRenameIn,
        actor: Annotated[Actor, Depends(on_workspace)],
    ) -> Any:
        return ok(await team_admin.rename(actor, team_id, body.name))

    @app.post(
        "/v1/settings/teams/{team_id}/archive",
        name="archive",
        tags=["teams"],
        response_model=Envelope[WorkspaceTeamOut],
        responses=ERRORS,
    )
    async def archive_team(  # pyright: ignore[reportUnusedFunction]
        _: Tx, team_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        """The team leaves its members' next tokens and takes no new members; what it owns stays its own."""
        return ok(await team_admin.set_status(actor, team_id, archived=True))

    @app.post(
        "/v1/settings/teams/{team_id}/restore",
        name="restore",
        tags=["teams"],
        response_model=Envelope[WorkspaceTeamOut],
        responses=ERRORS,
    )
    async def restore_team(  # pyright: ignore[reportUnusedFunction]
        _: Tx, team_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        return ok(await team_admin.set_status(actor, team_id, archived=False))

    async def on_workspace_open(claims: Annotated[Claims, Depends(claims_open)]) -> Actor:
        return Actor(str(claims["tenant_id"]), "*", str(claims["sub"]), new_id("req"))

    @app.post(
        "/v1/workspace/transfer",
        name="transfer",
        tags=["workspace"],
        response_model=Envelope[WorkspaceStateOut],
        responses=ERRORS,
    )
    async def transfer_workspace(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: TransferIn, actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Any:
        """The owner hands the workspace to an account admin, at once and audited; the old owner stays an
        admin. Only the owner (`workspace.manage`); 409 `not_an_account_admin` for a target without access.manage in
        every team."""
        return ok(await lifecycle.transfer(actor, body.user_id))

    @app.post("/v1/workspace/leave", name="leave", tags=["workspace"], status_code=204, responses=ERRORS)
    async def leave_workspace(_: Tx, actor: Annotated[Actor, Depends(on_workspace)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        """The caller leaves every team of the workspace and their sessions end; the owner is refused with 409
        `owner_must_transfer` until they transfer."""
        await lifecycle.leave(actor)
        return Response(status_code=204)

    @app.post(
        "/v1/workspace/close",
        name="close",
        tags=["workspace"],
        response_model=Envelope[WorkspaceStateOut],
        responses=ERRORS,
    )
    async def close_workspace(  # pyright: ignore[reportUnusedFunction]
        body: WorkspaceCloseIn,
        actor: Annotated[Actor, Depends(on_workspace)],
        reader: Annotated[UsageReader, Depends(team_usage)],
    ) -> Any:
        """Deletes the workspace: it closes at once, its owner can restore it for the window, then its records go.
        Only the owner, typing its name; 409 `runs_in_progress` while any team runs, 503 `usage_unavailable` when that
        cannot be checked."""
        return ok(await lifecycle.close(actor, body.name, reader))

    @app.post(
        "/v1/workspace/restore",
        name="restore",
        tags=["workspace"],
        response_model=Envelope[WorkspaceStateOut],
        responses=ERRORS,
    )
    async def restore_workspace(_: Tx, actor: Annotated[Actor, Depends(on_workspace_open)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Reopens a closed workspace and the keys its close stopped; 409 `purged` once the purge has started."""
        return ok(await lifecycle.restore(actor))

    @app.post("/v1/settings/teams/{team_id}/leave", name="leave", tags=["teams"], status_code=204, responses=ERRORS)
    async def leave_team(  # pyright: ignore[reportUnusedFunction]
        _: Tx, team_id: Annotated[str, Path(pattern=RECORD_ID)], actor: Annotated[Actor, Depends(on_workspace)]
    ) -> Response:
        """The caller leaves one team; its last admin is refused with 409 `last_admin`."""
        await lifecycle.leave_team(actor, team_id)
        return Response(status_code=204)

    @app.get(
        "/v1/settings/teams/{team_id}/delete-check",
        name="delete_check",
        tags=["teams"],
        response_model=Envelope[TeamDeleteCheckOut],
        responses=ERRORS,
    )
    async def team_delete_check(  # pyright: ignore[reportUnusedFunction]
        team_id: Annotated[str, Path(pattern=RECORD_ID)],
        actor: Annotated[Actor, Depends(on_workspace)],
        reader: Annotated[UsageReader, Depends(team_usage)],
    ) -> Any:
        """Whether an account admin may delete the team now, and each reason not: archived days left, live
        workflows by name, and `usageKnown` false when agents-service did not answer."""
        return ok(await lifecycle.delete_check(actor, team_id, reader))

    @app.delete("/v1/settings/teams/{team_id}", name="delete", tags=["teams"], status_code=204, responses=ERRORS)
    async def delete_team(  # pyright: ignore[reportUnusedFunction]
        team_id: Annotated[str, Path(pattern=RECORD_ID)],
        actor: Annotated[Actor, Depends(on_workspace)],
        reader: Annotated[UsageReader, Depends(team_usage)],
    ) -> Response:
        """Deletes a team archived for the window with no live workflow; account admins only. Its row and audit
        entries stay; its members and assignments go and its name is free again."""
        await lifecycle.delete_team(actor, team_id, reader)
        return Response(status_code=204)

    keys = ApiKeys(KeyStore(store.db), people)

    @app.get("/v1/settings/lookups", tags=["api-keys"], response_model=Envelope[SettingsLookups], responses=ERRORS)
    async def settings_lookups(_: Tx, __: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The scopes an API key is created with, each with what it lets the key call: the list the key check
        enforces (`ops_identity.KEY_SCOPES`), so the keys screen never offers one the service refuses."""
        return ok({"apiScopes": [{"value": v, "label": label} for v, label in KEY_SCOPES.items()]})

    @app.get(
        "/v1/api-keys", name="list", tags=["api-keys"], response_model=Envelope[ListResult[ApiKeyOut]], responses=ERRORS
    )
    async def list_api_keys(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        target_kind: Annotated[Literal["agent", "workflow", "mcp_link"] | None, Query(alias="targetKind")] = None,
        target_id: Annotated[str | None, Query(alias="targetId", max_length=64)] = None,
    ) -> Any:
        """The team's keys on the shared list contract, newest first, searched on name;
        `targetKind` and `targetId` keep the keys made for one target, as an MCP link's Keys tab lists them. The
        filters are declared here so a bad value is refused; ListQuery reads the same keys as its filters."""
        del target_kind, target_id
        return ok(await keys.list(actor, q))

    @app.post(
        "/v1/api-keys",
        name="create",
        tags=["api-keys"],
        status_code=201,
        response_model=Envelope[ApiKeyCreated],
        responses=ERRORS,
    )
    async def create_api_key(_: Tx, body: ApiKeyIn, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        target = body.target.model_dump() if body.target else None
        return ok(await keys.create(actor, body.name, list(body.scopes), body.expires_in_days, target), status=201)

    @app.get(
        "/v1/api-key-summaries",
        name="summaries",
        tags=["api-keys"],
        response_model=Envelope[list[ApiKeySummary]],
        responses=ERRORS,
    )
    async def api_key_summaries(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        request: Request,
        token: Annotated[str, Depends(_bearer)],
    ) -> Any:
        """Every team's keys in the workspace with what each serves: for agents-service's list of API channels
        (a service token with the `settings:view` scope), or for a person who manages access across the workspace
        (`can('access', 'manage')` in every team), as an admin may do everything."""
        if not readers.signs(token):
            claims = await claims_of(request, token)
            actor = Actor(str(claims["tenant_id"]), ANY_TEAM, str(claims["sub"]), new_id("req"))
            await people.require_admin(actor, "access", "manage", doing="see every team's API keys")
            return ok(await keys.summaries(actor.tenant_id))
        svc = await service_of(token)
        if "settings:view" not in svc.scopes:
            raise Forbidden("This service token does not hold the settings:view scope.", code="scope_required")
        return ok(await keys.summaries(svc.tenant_id))

    @app.post(
        "/v1/api-keys/{key_id}/revoke",
        name="revoke",
        tags=["api-keys"],
        response_model=Envelope[ApiKeyOut],
        responses=ERRORS,
    )
    async def revoke_api_key(  # pyright: ignore[reportUnusedFunction]
        _: Tx, key_id: Annotated[str, Path(pattern=KEY_ID)], actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        return ok(await keys.revoke(actor, key_id))

    reader = AuditReader(AuditLog(store.db), team_store, people)

    @app.get("/v1/audit", name="read", tags=["audit"], response_model=Envelope[AuditPage], responses=ERRORS)
    async def read_audit(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        *,
        actor: Annotated[Actor, Depends(acting)],
        action: Annotated[str | None, Query(max_length=80)] = None,
        kind: Annotated[AuditKind | None, Query()] = None,
        view: Annotated[Literal["all", "changes", "publishes", "access", "deletions", "sign_ins"], Query()] = "all",
        actor_id: Annotated[str | None, Query(alias="actor", max_length=320)] = None,
        target_kind: Annotated[str | None, Query(alias="targetKind", max_length=40)] = None,
        since: Annotated[str | None, Query(alias="from", pattern=ISO_TIME)] = None,
        until: Annotated[str | None, Query(alias="to", pattern=ISO_TIME)] = None,
        q: ListQuery,
    ) -> Any:
        """The team's entries on the shared list contract, newest first then by id; `ids` names entries. The filters
        narrow the page; `facets` and `viewCounts` count every entry the reader may see."""
        filters = {"action": action, "kind": kind, "view": view, "actor": actor_id, "target_kind": target_kind}
        filters |= {"from": since, "to": until}
        return ok(await reader.page(actor, filters, q))

    @app.get(
        "/v1/audit/export",
        name="export",
        tags=["audit"],
        response_class=Response,
        responses={
            **ERRORS,
            200: {
                "content": {"text/csv": {"schema": {"type": "string"}}, "application/x-ndjson": {}},
                "description": "Every matching entry, one a line",
            },
        },
    )
    async def export_audit(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        *,
        actor: Annotated[Actor, Depends(acting)],
        fmt: Annotated[ExportFormat, Query(alias="format")] = "csv",
        action: Annotated[str | None, Query(max_length=80)] = None,
        kind: Annotated[AuditKind | None, Query()] = None,
        view: Annotated[Literal["all", "changes", "publishes", "access", "deletions", "sign_ins"], Query()] = "all",
        actor_id: Annotated[str | None, Query(alias="actor", max_length=320)] = None,
        target_kind: Annotated[str | None, Query(alias="targetKind", max_length=40)] = None,
        since: Annotated[str | None, Query(alias="from", pattern=ISO_TIME)] = None,
        until: Annotated[str | None, Query(alias="to", pattern=ISO_TIME)] = None,
    ) -> Response:
        """The entries the Audit page's filters show, every page of them, as a CSV or JSON lines file, newest first.
        The reader needs audit view, as for the page; 422 `export_too_large` names the limit past which it refuses."""
        filters = {"action": action, "kind": kind, "view": view, "actor": actor_id, "target_kind": target_kind}
        filters |= {"from": since, "to": until}
        made = await reader.export(actor, filters, fmt)
        disposition = f'attachment; filename="{made.filename}"'
        return Response(made.body, media_type=made.media_type, headers={"Content-Disposition": disposition})

    @app.get(
        "/v1/invites/{token}", name="read", tags=["invites"], response_model=Envelope[InvitePreview], responses=ERRORS
    )
    async def read_invite(_: Tx, token: Annotated[str, Path(pattern=INVITE_TOKEN)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        return ok(await people.preview(token))

    @app.post(
        "/v1/invites/{token}/accept",
        name="accept",
        tags=["invites"],
        response_model=Envelope[SessionOut],
        responses=ERRORS,
    )
    async def accept_invite(  # pyright: ignore[reportUnusedFunction]
        token: Annotated[str, Path(pattern=INVITE_TOKEN)],
        body: AcceptIn,
        authorization: Annotated[str | None, Header()] = None,
    ) -> Any:
        """A new person accepts with the link alone; a person who already has an account sends their own session."""
        request_id = new_id("req")
        caller = str((await auth.session_of(_bearer(authorization)))[1]["sub"]) if authorization else None
        encoded = await passwords.hash(body.password) if body.password is not None and caller is None else None
        invite, user_id = await people.accept(token, body.name, caller=caller, request_id=request_id)
        user = await store.user(invite.tenant_id, user_id)
        if user is None:
            raise Unauthorized("Sign in again.")
        # The link alone proves the invite was received; a password set with it is how the person signs in after.
        method = "invite"
        if encoded is not None and await signin_store.password_allowed(user.tenant_id):
            await signin_store.set_password(user.tenant_id, user.id, encoded, at=now_iso())
            method = "password"
        return ok(_issued(await auth.start_session(user, request_id=request_id, method=method)))

    return app


def create_internal_app(store: IdentityStore, *, services: ServiceAuth, signer: Ed25519Signer | None = None) -> FastAPI:
    """`services` trusts the calling services' keys; it is built without a tenant scope, because introspection is
    how a caller learns the tenant (I13). With `signer` (the people-token key) it also mints acting-for tokens."""
    keys = Keys(store)
    app = FastAPI(title="Ops AI platform service (internal)", version="0.1.0", generate_unique_id_function=operation_id)
    install_error_handlers(app)
    mark_public(app, default="internal")

    @app.post(
        "/v1/auth/introspect",
        tags=["auth"],
        dependencies=[Depends(services.principal)],
        response_model=Envelope[Principal],
        responses=ERRORS,
    )
    async def introspect(body: Introspect) -> Any:  # pyright: ignore[reportUnusedFunction]
        return ok(await keys.introspect(body.api_key))

    @app.get(
        "/v1/permission-version",
        tags=["auth"],
        response_model=Envelope[PermissionVersionOut],
        responses=ERRORS,
    )
    async def permission_version(_: Tx, caller: Annotated[Caller, Depends(services.principal)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The tenant's permission version, which each service compares a person's token with so a role change decides
        on the next request. The service token names the tenant, never the request (I1)."""
        if not caller.tenant_id:
            raise Forbidden("The service token names no tenant.", code="tenant_required")
        return ok({"permissionVersion": await store.permission_version(caller.tenant_id)})

    @app.post(
        "/v1/audit-events",
        name="receive_event",
        tags=["audit"],
        response_model=Envelope[AuditEventOut],
        responses=ERRORS,
    )
    async def receive_audit_event(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: AuditEventIn, caller: Annotated[Caller, Depends(services.principal)]
    ) -> Any:
        """An audit entry another service recorded with the change it describes (ops_store.audit), delivered by that
        service's relay, so the Audit page reads one log for the whole account. The token holds `audit:create` and
        names the tenant and team; the same entry twice is kept once."""
        if AUDIT_SCOPE not in caller.scopes:
            raise Forbidden(f"This service token does not hold the {AUDIT_SCOPE} scope.", code="scope_required")
        if not caller.tenant_id or not caller.team_id:
            raise Forbidden("An audit entry's token names its workspace and team.", code="team_required")
        written = await record_delivered(
            store.db,
            tenant_id=caller.tenant_id,
            entry_id=body.key,
            team_id=caller.team_id,
            actor=body.actor,
            payload=body.payload.model_dump(by_alias=True),
        )
        return ok({"id": body.key, "written": written})

    if signer is not None:
        acting = ActingFor(store, signer, workspace=WorkspaceStore(store.db))

        @app.post(
            "/v1/acting-for-tokens",
            tags=["auth"],
            response_model=Envelope[ActingForOut],
            responses=ERRORS,
        )
        async def acting_for_token(  # pyright: ignore[reportUnusedFunction]
            _: Tx, body: ActingForIn, caller: Annotated[Caller, Depends(services.principal)]
        ) -> Any:
            """A 60-second token naming the person a tool call acts for; the service token names the tenant and
            the team, never the body (I1)."""
            if not caller.tenant_id or not caller.team_id:
                raise Forbidden("The service token names no tenant or team.", code="tenant_required")
            issued = await acting.mint(
                service=caller.sub,
                tenant_id=caller.tenant_id,
                email=body.email,
                team_id=caller.team_id,
                audience=body.audience,
            )
            return ok({"token": issued.token, "expiresAt": issued.expires_at})

    return app
