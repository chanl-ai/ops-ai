"""platform-service on the compose PostgreSQL (`make db-up`), migrated by its own chain, each test on fresh tenants,
and on a scratch SQL Server database holding the chain's golden DDL when OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD are set
(ops_store.testing). The files in BOTH_DATABASES run on both; the rest run on PostgreSQL alone."""

from __future__ import annotations

import hashlib
import html
import os
import re
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ops_email import MemorySender
from ops_identity import ServiceAuth
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_platform.api.app import create_internal_app, create_public_app
from ops_platform.keys import dev_signer
from ops_platform.signin_options import SignInOptions
from ops_platform.store.identity import IdentityStore
from ops_platform.store.roles import ensure_builtin_roles, mirror_membership
from ops_platform.store.tables import (
    api_keys,
    members,
    oauth_address_counts,
    role_assignments,
    teams,
    tenants,
    users,
)
from ops_platform.store.tenancy import SESSION_LOOKUP, TenantDb
from ops_policy import Ed25519Signer
from ops_service_kit.contract import response_checker
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.public_address import PublicFetch
from ops_service_kit.settings import Settings
from ops_service_kit.testapps import released_apps
from ops_service_kit.testdb import isolate_from_stack, refusal, unanswered_endpoints, use_worker_database
from ops_signin.dns import TxtResolver
from ops_signin.fake_idp import FakeDns, self_signed
from ops_signin.fake_idp import create_app as create_idp
from ops_store import hang_watch
from ops_store.dialect import dialect_of
from ops_store.testing import DATABASES, NO_SQL_SERVER, postgresql_only, sql_server_schema

ROOT = Path(__file__).parents[1]
DEMO_PASSWORD = "demo-password-for-tests"
# The calling service's own key, trusted by the internal app for that service only (I13).
CALLER = Ed25519Signer.generate("svc-agents-1")
SERVICES = ServiceAuth(
    audience="platform",
    verifiers={CALLER.kid: (CALLER.verifier("platform"), "agents")},
    tenant_scoped=False,
    scopes={"agents": ["audit:create"]},
)
SERVICE_TOKEN = service_token(CALLER, service="agents", audience="platform", tenant_id=None, ttl_s=TEST_TOKEN_TTL_S)
SERVICE = {"Authorization": f"Bearer {SERVICE_TOKEN}"}


# The test files that run on SQL Server too; the store-mssql job in .github/workflows/ci.yml runs the same list.
# test_saml_sign_in_migration.py is not here: no SQL Server database is older than 0041, so none runs 0034 (BASELINE in
# deploy/database/mssql.py, which pins an earlier step, says why).
BOTH_DATABASES = frozenset(
    {
        "test_store_both_databases.py",
        "test_lookup_exposure.py",
        "test_migrations.py",
        "test_rls.py",
        "test_policies.py",
        "test_risk_corpus.py",
        "test_risk_projects.py",
        "test_access_check.py",
        "test_acting_for.py",
        "test_api_key_target.py",
        "test_audit_events.py",
        "test_bootstrap.py",
        "test_boundary.py",
        "test_cors.py",
        "test_custom_roles.py",
        "test_self_approval_migration.py",
        "test_self_approval_reset_migration.py",
        "test_dev_sign_in.py",
        "test_flags.py",
        "test_identity_seam.py",
        "test_introspect.py",
        "test_member_options.py",
        "test_members.py",
        "test_app_changes_policies.py",
        "test_reply_pins.py",
        "test_saml_security.py",
        "test_seed.py",
        "test_team_names.py",
        "test_tenancy_mode.py",
        "test_workspace_admin.py",
        "test_body_name_pins.py",
        "test_signin_lockout.py",
        "test_signin_password.py",
        "test_signin_reinvite.py",
        "test_auth.py",
        "test_holders.py",
        "test_signin_secrets.py",
        "test_api_keys.py",
        "test_step_up.py",
        "test_role_assignments.py",
        "test_risk_register.py",
        "test_risk_reviews.py",
        "test_risk_list_paging.py",
        "test_risk_project_edit.py",
        "test_risk_assessment.py",
        "test_risk_assessment_form.py",
        "test_risk_evidence.py",
        "test_risk_intake_overlap.py",
    }
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "postgresql_only(why): runs on PostgreSQL only, for the reason given")
    use_worker_database()
    hang_watch.register(config)
    isolate_from_stack()
    # The app asks agents-service what a team still runs; a test that needs an answer passes its own `usage`, and the
    # rest get an address nothing answers on.
    unanswered_endpoints("agents")
    # Before any fixture or migration: the test database only, never the live one (ops_service_kit.testdb).
    if (why := refusal(Settings().database_url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.exit(why, returncode=4)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if item.path.name not in BOTH_DATABASES and item.get_closest_marker("postgresql_only") is None:
            item.add_marker(pytest.mark.postgresql_only("not in BOTH_DATABASES"))
    keep, dropped = postgresql_only(items)
    if dropped:
        config.hook.pytest_deselected(items=[i for i in items if i not in keep])
        items[:] = keep
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        for nodeid, why in dropped:
            if terminal is not None and why != "not in BOTH_DATABASES":
                terminal.write_line(f"postgresql only: {nodeid}: {why}")


def alembic_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


@pytest.fixture(scope="session", params=DATABASES)
def database_url(request: pytest.FixtureRequest) -> Iterator[str]:
    """The chain on PostgreSQL, and a scratch SQL Server database holding its golden DDL when OPS_MSSQL_SERVER and
    MSSQL_SA_PASSWORD are set (ops_store.testing); a file outside BOTH_DATABASES gets the PostgreSQL case only."""
    if request.param == "postgresql":
        command.upgrade(alembic_config(), "head")
        yield Settings().database_url
        return
    with sql_server_schema("platform", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as url:
        if url is None:
            pytest.skip(NO_SQL_SERVER)
        yield url


@pytest.fixture(scope="session")
def store_url(database_url: str) -> str:
    return database_url


@asynccontextmanager
async def seed_tx(engine: AsyncEngine, tenant: str) -> AsyncGenerator[AsyncConnection]:
    """A transaction that writes a test's own rows of `tenant` past the row policies. PostgreSQL's test login owns the
    tables, which row security does not filter; SQL Server applies its security policies to every user, the
    administrator too, so there the rows are written in the tenant they carry (tools-service's `setup_tx`)."""
    if engine.dialect.name != "mssql":
        async with engine.begin() as c:
            yield c
        return
    async with TenantDb(engine).tenant_tx(tenant) as c:
        yield c


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


class SteppedClock:
    """The real time plus a stored offset that a test moves forward: sessions read it, so a window of seconds passes
    with no sleep. Rows the test seeds carry the real time, which an offset of seconds leaves in the same order."""

    def __init__(self) -> None:
        self.offset = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += timedelta(seconds=seconds)


@dataclass
class Person:
    tenant_id: str
    user_id: str
    email: str
    teams: dict[str, str] = field(default_factory=dict[str, str])  # team id -> role


@dataclass
class Platform:
    public: httpx.AsyncClient
    internal: httpx.AsyncClient
    engine: AsyncEngine
    signer: Ed25519Signer
    store: IdentityStore
    public_app: FastAPI
    internal_app: FastAPI
    clock: SteppedClock

    async def person(
        self, *, roles: tuple[str, ...] = ("admin",), email: str | None = None, tenant_id: str | None = None
    ) -> Person:
        """A user in a tenant (new unless given) with one team per role, written as the superuser, with the built-in
        role assignments the member routes would have written."""
        now = now_iso()
        tenant = tenant_id or new_id("ten")
        user = new_id("usr")
        address = email or f"{user}@bank.test"
        p = Person(tenant, user, address)
        async with seed_tx(self.engine, tenant) as c:
            if tenant_id is None:
                await c.execute(
                    tenants.insert().values(
                        id=tenant,
                        name=tenant,
                        status="active",
                        allowed_domains=[],
                        created_at=now,
                        security_team_id="team_security",
                    )
                )
                await ensure_builtin_roles(c, tenant, at=now)
            await c.execute(
                users.insert().values(
                    id=user, tenant_id=tenant, email=address, name="Ana Ops", status="active", created_at=now
                )
            )
            for role in roles:
                team = new_id("team")
                await c.execute(
                    teams.insert().values(
                        id=team,
                        tenant_id=tenant,
                        name=f"Team {role} {team}",
                        owner_groups=[],
                        scope="owned",
                        created_at=now,
                    )
                )
                await c.execute(
                    members.insert().values(
                        id=new_id("mem"),
                        tenant_id=tenant,
                        team_id=team,
                        user_id=user,
                        email=address,
                        role=role,
                        status="active",
                        created_at=now,
                        updated_at=now,
                    )
                )
                p.teams[team] = role
                await mirror_membership(
                    c,
                    tenant_id=tenant,
                    team_id=team,
                    user_id=user,
                    member_role=role,
                    security_team="team_security",
                    granted_by="test",
                    at=now,
                )
        return p

    async def api_key(self, p: Person, *, scopes: tuple[str, ...] = ("read",), **state: str) -> str:
        """A key bound to the person's first team; returns the full `ok_<id>.<secret>` text."""
        key_id, secret = new_id("key"), new_id("sec")
        async with seed_tx(self.engine, p.tenant_id) as c:
            await c.execute(
                api_keys.insert().values(
                    id=key_id,
                    tenant_id=p.tenant_id,
                    team_id=next(iter(p.teams)),
                    name="ci",
                    prefix=key_id,
                    secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
                    scopes=list(scopes),
                    created_by=p.user_id,
                    created_at=now_iso(),
                    **state,
                )
            )
        return f"ok_{key_id}.{secret}"

    async def sign_in(self, p: Person, password: str = DEMO_PASSWORD) -> httpx.Response:
        return await self.public.post("/v1/auth/sign-in", json={"email": p.email, "password": password})


def rig_address() -> dict[str, str]:
    """A source address of the rig's own, forwarded by its trusted peer: wrong passwords count per address in a
    database the session's tests share and later runs keep, so one shared address would lock every test out."""
    return {"X-Forwarded-For": f"10.{secrets.randbelow(256)}.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}"}


@pytest.fixture
async def platform(engine: AsyncEngine, database_url: str) -> AsyncIterator[Platform]:
    store = IdentityStore.open(database_url)
    signer = dev_signer()
    clock = SteppedClock()
    public = create_public_app(
        store, signer, demo_password=DEMO_PASSWORD, audiences=["platform", "agents"], clock=clock
    )
    internal = create_internal_app(store, services=SERVICES, signer=signer)
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=public),
            base_url="http://platform",
            event_hooks={"response": [response_checker(public)]},
            headers=rig_address(),
        ) as pub,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=internal),
            base_url="http://platform-internal",
            event_hooks={"response": [response_checker(internal)]},
        ) as inner,
    ):
        yield Platform(pub, inner, engine, signer, store, public, internal, clock)
    await store.close()


# The database user platform-service's login maps to on SQL Server (grants.sql); the rig connects as the administrator.
RUNTIME = "ops_platform_runtime"


@asynccontextmanager
async def as_tenant_role(db: TenantDb, tenant: str | None) -> AsyncGenerator[AsyncConnection]:
    """A transaction as the tenant role, in `tenant` or (None) in no tenant, as the lookups run: `ops_platform_tenant`
    on PostgreSQL (tenant_tx sets it), the runtime user on SQL Server, impersonated and reverted here."""
    async with db.tenant_tx(tenant) if tenant else db.system_tx(SESSION_LOOKUP) as c:
        mssql = dialect_of(c) == "mssql"
        if mssql:
            await c.execute(sa.text(f"EXECUTE AS USER = N'{RUNTIME}'"))
        yield c
        if mssql:
            await c.execute(sa.text("REVERT"))


# ── Sign-in providers: the public app with a fake identity provider, a mail sender that keeps what it sends,
# and one tenant whose Security team admin configures its providers ──

IDP = "http://idp.test"
CONSOLE = "http://console.test"
PUBLIC_URL = "http://platform"
# tools-service's public base, as a proxy serves both services under one origin on different paths.
MCP_URL = "http://ops.test/api/tools"
OIDC_SECRET = "bank-oidc"
# The address the rig's resolver gives the fake identity provider's host: public, so provider fetches pass the guard
# the way a real provider's would. A test swaps the resolver's answer to show the guard refusing.
IDP_ADDRESS = "93.184.216.34"


@dataclass
class RigResolver:
    answers: dict[str, list[str]] = field(default_factory=lambda: {"idp.test": [IDP_ADDRESS]})

    async def resolve(self, host: str, port: int) -> list[str]:
        return self.answers.get(host, [])


# The SAML service provider's key pair every rig's platform-service holds.
SP_KEY, SP_CERT = self_signed("sp")


@dataclass
class Round:
    """One SSO round trip: where the provider's answer sent the browser, the console query, and the completion."""

    location: str
    query: dict[str, str]
    flow_key: str
    completed: httpx.Response | None


@dataclass
class SignInRig:
    public: httpx.AsyncClient
    idp: httpx.AsyncClient
    mail: MemorySender
    engine: AsyncEngine
    tenant: str
    security_team: str
    ops_team: str
    admin: dict[str, str]
    app: FastAPI
    resolver: RigResolver
    # The engine the app's own stores use (`engine` is the superuser's, for setting rows up).
    app_engine: AsyncEngine
    # What the rig's app was built with, for a test that builds a second app with one option changed.
    options: SignInOptions
    store: IdentityStore
    # A domain of this run's own: email domains are unique across tenants, and the test database outlives a run.
    zone: str = field(default_factory=lambda: f"{secrets.token_hex(4)}.bank.test")

    async def person(self, email: str, *, role: str = "viewer", tenant: str | None = None) -> str:
        """A person in the rig's tenant (or `tenant`), a member of a new team with `role`."""
        now = now_iso()
        tenant = tenant or self.tenant
        user, team = new_id("usr"), new_id("team")
        async with seed_tx(self.engine, tenant) as c:
            await c.execute(
                users.insert().values(
                    id=user, tenant_id=tenant, email=email, name=email, status="active", created_at=now
                )
            )
            await c.execute(
                teams.insert().values(
                    id=team, tenant_id=tenant, name=f"T {team}", owner_groups=[], scope="owned", created_at=now
                )
            )
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=tenant, team_id=team, user_id=user, email=email, role=role,
                    status="active", created_at=now, updated_at=now,
                )
            )  # fmt: skip
            await mirror_membership(
                c, tenant_id=tenant, team_id=team, user_id=user, member_role=role, security_team=self.security_team,
                granted_by="test", at=now,
            )  # fmt: skip
        return user

    async def security_admin_only(self, email: str) -> dict[str, str]:
        """Headers of an admin of the Security team who holds no role in every team: settings.manage, but not a
        workspace admin."""
        user, now = new_id("usr"), now_iso()
        async with seed_tx(self.engine, self.tenant) as c:
            await c.execute(
                users.insert().values(
                    id=user, tenant_id=self.tenant, email=email, name="S", status="active", created_at=now
                )
            )
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=self.tenant, team_id=self.security_team, user_id=user, email=email,
                    role="admin", status="active", created_at=now, updated_at=now,
                )
            )  # fmt: skip
            await mirror_membership(
                c, tenant_id=self.tenant, team_id=self.security_team, user_id=user, member_role="admin",
                security_team=self.security_team, granted_by="test", at=now,
            )  # fmt: skip
        r = await self.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
        return {"Authorization": f"Bearer {r.json()['data']['token']}", "X-Team-Id": self.security_team}

    async def configure(
        self, provider_id: str, body: dict[str, Any], *, headers: dict[str, str] | None = None, verify: bool = True
    ) -> httpx.Response:
        """Saves a provider and, with `verify`, proves each of its new domains the way a bank would: publishes the
        claim's TXT record at the fake DNS and asks platform-service to check it."""
        r = await self.public.put(
            f"/v1/settings/sign-in/providers/{provider_id}", json=body, headers=headers or self.admin
        )
        if verify and r.status_code == 200:
            for check in r.json()["data"]["verification"]:
                if check["verifiedAt"] is None:
                    await self.verify_domain(check["domain"], check["record"]["value"], headers=headers)
        return r

    async def publish_txt(self, domain: str, *values: str) -> None:
        assert (await self.idp.put(f"/dns/txt/{domain}", json={"values": list(values)})).status_code == 200

    async def verify_domain(
        self, domain: str, value: str | None = None, *, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        """Publishes `value` (when given) as the domain's TXT record, then asks platform-service to verify it."""
        if value is not None:
            await self.publish_txt(domain, value)
        r = await self.public.post(f"/v1/settings/sign-in/domains/{domain}/verify", headers=headers or self.admin)
        assert value is None or r.status_code == 200, r.text
        return r

    async def oidc(self, domain: str, *, name: str = "bank", jit: bool = True, enabled: bool = True) -> str:
        provider = new_id("sip")
        body: dict[str, Any] = {
            "kind": "oidc",
            "label": "Bank SSO",
            "enabled": enabled,
            "domains": [domain],
            "oidc": {"issuer": f"{IDP}/oidc/{name}", "clientId": "ops-console", "clientSecretRef": OIDC_SECRET},
        }
        if jit:
            body["jit"] = {"team": self.ops_team, "role": "chat_user"}
        r = await self.configure(provider, body)
        assert r.status_code == 200, r.text
        return provider

    async def saml(self, domain: str, *, name: str = "bank") -> str:
        provider = new_id("sip")
        cert = (await self.idp.get(f"/saml/{name}/certificate")).text
        body = {
            "kind": "saml",
            "label": "Bank SAML",
            "domains": [domain],
            "saml": {"idpEntityId": f"{IDP}/saml/{name}", "ssoUrl": f"{IDP}/saml/{name}/sso", "certificate": cert},
            "jit": {"team": self.ops_team, "role": "chat_user"},
        }
        r = await self.configure(provider, body)
        assert r.status_code == 200, r.text
        return provider

    async def answer(
        self,
        redirect_url: str,
        *,
        user: str,
        stale: bool = False,
        idp_path: str | None = None,
        at_idp: dict[str, str] | None = None,
    ) -> str:
        """Signs `user` in at the identity provider and hands its answer to platform-service; returns the console URL
        platform-service sent the browser to. `idp_path` sends the request to another provider than the one asked;
        `at_idp` adds the fake provider's own knobs (`subject`, `verified`)."""
        url = httpx.URL(redirect_url)
        params = dict(url.params) | {"user": user} | ({"stale": "1"} if stale else {}) | (at_idp or {})
        page = await self.idp.get(idp_path or url.path, params=params)
        if page.status_code == 302:
            back = httpx.URL(page.headers["location"])
            r = await self.public.get(back.path, params=dict(back.params))
        else:
            r = await self.post_form(page.text)
        assert r.status_code == 303, r.text
        return r.headers["location"]

    async def post_form(self, page: str, *, to: str | None = None) -> httpx.Response:
        """Posts the identity provider's auto-submit form to platform-service, at the consumer URL the form names
        (or `to`), as the browser would."""
        form = {k: html.unescape(v) for k, v in re.findall(r'name="(\w+)" value="([^"]*)"', page)}
        action = re.search(r'action="([^"]*)"', page)
        assert action is not None, page[:200]
        return await self.public.post(
            to or httpx.URL(html.unescape(action.group(1))).path,
            content=urlencode(form),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    async def stepped_up(self, email: str) -> tuple[dict[str, str], str]:
        """A password session for `email` and its fresh step-up token; taken before a provider turns password off."""
        r = await self.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
        assert r.status_code == 200, r.text
        auth = {"Authorization": f"Bearer {r.json()['data']['token']}"}
        up = await self.public.post("/v1/auth/step-up", json={"password": DEMO_PASSWORD}, headers=auth)
        assert up.status_code == 200, up.text
        return auth, up.json()["data"]["token"]

    def mailed_invite(self, email: str) -> str:
        """The newest link invite token mailed to `email`."""
        found = [m for k, m in self.mail.sent.items() if k.startswith("link-invite:") and email in m.to]
        assert found, f"no link invite mailed to {email}"
        match = re.search(r"/invite/(inv_[A-Za-z0-9_-]+)", found[-1].body)
        assert match is not None
        return match.group(1)

    async def sign_in_sso(
        self,
        email: str,
        *,
        user: str | None = None,
        stale: bool = False,
        invite: str | None = None,
        at_idp: dict[str, str] | None = None,
    ) -> Round:
        body = {"email": email} | ({"invite": invite} if invite else {})
        r = await self.public.post("/v1/auth/sso/start", json=body)
        assert r.status_code == 200, r.text
        start = r.json()["data"]
        location = await self.answer(start["redirectUrl"], user=user or email, stale=stale, at_idp=at_idp)
        query = dict(httpx.URL(location).params)
        completed = None
        if "code" in query:
            completed = await self.public.post(
                "/v1/auth/sso/complete", json={"code": query["code"], "flowKey": start["flowKey"]}
            )
        return Round(location, query, start["flowKey"], completed)


@pytest.fixture
async def signin(engine: AsyncEngine, database_url: str) -> AsyncIterator[SignInRig]:
    security, ops, tenant = new_id("team"), new_id("team"), new_id("ten")
    store = IdentityStore.open(database_url)
    mail = MemorySender()
    fake_dns = FakeDns()
    dns_port, stop_dns = fake_dns.serve()
    resolver = RigResolver()
    options = SignInOptions(
        password_iterations=1_000,
        password_min_length=12,
        flow_ttl_s=600,
        reset_ttl_s=3600,
        http_timeout_s=15.0,
        public_url=PUBLIC_URL,
        console_url=CONSOLE,
        mcp_url=MCP_URL,
        mail=mail,
        transport=httpx.ASGITransport(app=create_idp(IDP, fake_dns)),
        dns=TxtResolver([f"127.0.0.1:{dns_port}"], timeout_s=2),
        saml_sp_key=SecretStr(SP_KEY),
        saml_sp_certificate=SP_CERT,
        fetch=PublicFetch(resolver=resolver, require_https=False),
    )
    public = create_public_app(
        store,
        dev_signer(),
        demo_password=DEMO_PASSWORD,
        audiences=["platform", "agents"],
        signin=options,
    )
    now = now_iso()
    admin_email = f"{new_id('sec')}@bank.test"
    async with seed_tx(engine, tenant) as c:
        # Registrations and sign-in starts are counted per caller in the database, which the session's tests share;
        # each rig starts with no caller counted, so one test's requests never use up another's minute.
        await c.execute(oauth_address_counts.delete())
        await c.execute(
            tenants.insert().values(
                id=tenant, name=tenant, status="active", allowed_domains=[], created_at=now, security_team_id=security
            )
        )
        await ensure_builtin_roles(c, tenant, at=now)
        admin = new_id("usr")
        await c.execute(
            users.insert().values(
                id=admin, tenant_id=tenant, email=admin_email, name="Sam", status="active", created_at=now
            )
        )
        for team in (security, ops):
            await c.execute(
                teams.insert().values(
                    id=team, tenant_id=tenant, name=team, owner_groups=[], scope="owned", created_at=now
                )
            )
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=tenant, team_id=team, user_id=admin, email=admin_email, role="admin",
                    status="active", created_at=now, updated_at=now,
                )
            )  # fmt: skip
            await mirror_membership(
                c, tenant_id=tenant, team_id=team, user_id=admin, member_role="admin", security_team=security,
                granted_by="test", at=now,
            )  # fmt: skip
        # The rig's admin is also a workspace admin: Admin in every team.
        await c.execute(
            role_assignments.insert().values(
                id=new_id("ras"), tenant_id=tenant, subject_kind="person", subject_id=admin, role_id="admin",
                team_id="*", granted_by="test", reason="workspace admin", source="grant", created_at=now,
            )
        )  # fmt: skip
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=public),
            base_url=PUBLIC_URL,
            event_hooks={"response": [response_checker(public)]},
            headers=rig_address(),
        ) as pub,
        httpx.AsyncClient(transport=options.transport, base_url=IDP) as idp,
    ):
        r = await pub.post("/v1/auth/sign-in", json={"email": admin_email, "password": DEMO_PASSWORD})
        assert r.status_code == 200, r.text
        token = r.json()["data"]["token"]
        headers = {"Authorization": f"Bearer {token}", "X-Team-Id": security}
        # The client secret the OIDC providers name, saved by the workspace's Security admin.
        saved = await pub.put(f"/v1/settings/sign-in/secrets/{OIDC_SECRET}", json={"value": "s3cret"}, headers=headers)
        assert saved.status_code == 200, saved.text
        yield SignInRig(
            pub, idp, mail, engine, tenant, security, ops, headers, public, resolver, store.db.engine, options, store
        )
    stop_dns.set()
    await store.close()


@pytest.fixture(autouse=True)
def _release_apps() -> Iterator[None]:
    yield from released_apps()
