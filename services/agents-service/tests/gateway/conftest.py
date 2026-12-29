"""The gateway in-process on the compose PostgreSQL and OPA (`make db-up`), with the seed catalogue's tools."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.activities.catalog import load_catalog
from ops_agents.api.acting_for import thread_person
from ops_agents.api.app import PUBLIC_SCOPES
from ops_agents.store.graphs import GraphStore
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_email import MemorySender
from ops_identity import Principal, ServiceClient, dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_identity.testing import service_token as lasting_service_token
from ops_service_kit import opa_server
from ops_service_kit.ids import input_hash, new_id
from ops_service_kit.settings import Settings
from ops_tools.app import create_gateway_app
from ops_tools.approvals import RecordedReview
from ops_tools.modules import review_events
from ops_tools.modules.policy import OwnRequests, WriteApprovals
from ops_tools.opa import OpaClient
from ops_tools.registry import ToolRegistry
from ops_tools.store import CallLog
from ops_tools.store.calls import GatewayCall
from ops_tools.tokens import Binding, mint
from ops_tools.tools import LocalToolRunner

ROOT = Path(__file__).parents[2]
SEED = ROOT / "tests" / "fixtures" / "seed"
# This process's own OPA, never the shared one on :8181, whose key and policy any tools-service start rewrites.
OPA_URL = opa_server.session_url()
REVIEW_KEY = "test-review-key"
# agents-service's Ed25519 token for tools-service (dev key, dev only), naming the tenant it calls for; the gateway
# takes the caller from it. Minted per request so a long session never sends an expired one.
SUB = "service:agents"


def service_token(service: str = "agents") -> str:
    # agents-service claims the scopes its own client does on tools-service (ops_agents.api.app.PUBLIC_SCOPES);
    # another name claims none, so the gateway judges the identity alone.
    scopes = PUBLIC_SCOPES["tools"] if service == "agents" else []
    return lasting_service_token(
        dev_service_signer(),
        service=service,
        audience="tools",
        tenant_id="local",
        scopes=scopes,
        ttl_s=TEST_TOKEN_TTL_S,
    )


class EveryoneDecides:
    """platform-service's access check for the dev caller, who holds every cell and so Approvals decide: an asker
    deciding their own request is allowed. Without one the in-process gateway refuses every asker's own approval."""

    async def post(self, path: str, json: Any = None, *, tenant: str, team: str | None = None) -> Any:
        assert path == "/v1/access/check", path
        return {"allowed": True, "refusedBy": None}


class ServiceAuthHeader(httpx.Auth):
    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers.setdefault("Authorization", f"Bearer {service_token()}")
        yield request


@dataclass
class RecordedApprovals:
    """What agents-service's GET /v1/review-approvals answers the gateway, read from the review rows of the agents
    app under test (the route itself is test_review_approvals_route's). A fixture whose app keeps its own database
    points `engine` at it."""

    engine: AsyncEngine

    async def of_input(self, caller: Principal, thread: str, step: str, digest: str) -> RecordedReview:
        with tenant_scope(str(caller.tenant_id)):
            rows = await ReviewStore(self.engine).approvals_of_input(thread, step, digest)
            asked_by = await thread_person(self.engine, GraphStore(self.engine), thread)
        return RecordedReview(frozenset(a for a, _ in rows), asked_by)


def no_saved_rules(request: httpx.Request) -> httpx.Response:
    """platform-service's answer for a team that saved no approval settings (appChanges, appChangesByApp): every write
    without its own answer runs. Without a reader the gateway refuses every write (approval_rules_unavailable)."""
    key = request.url.path.rsplit("/", 1)[-1]
    return httpx.Response(200, json={"success": True, "data": {"key": key, "value": {}}})


def write_approvals() -> WriteApprovals:
    """The gateway's approval-rules reader, with platform-service faked at its HTTP boundary."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(no_saved_rules), base_url="http://platform")
    return WriteApprovals(ServiceClient(http, dev_service_signer(), "tools", "platform", ["settings:view"]))


@pytest.fixture(scope="session")
def gateway_db_url() -> str:
    url = Settings().database_url
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return url


@pytest.fixture
async def engine(gateway_db_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(gateway_db_url)
    yield e
    await e.dispose()


@dataclass
class Clock:
    """The gateway's clock, which judges token expiry; `at` fixes it, None follows the real time."""

    at: float | None = None

    def read(self) -> float:
        return self.at if self.at is not None else time.time()


@dataclass
class Decisions:
    """tools-service's modules, as the gateway's apply_tool_access reaches them: records each decision."""

    applied: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    async def apply_access_decision(self, tenant_id: str, module_id: str, **kw: Any) -> dict[str, Any]:
        self.applied.append({"tenant_id": tenant_id, "module_id": module_id, **kw})
        return {"id": kw["approval_id"], "status": "approved" if kw["decision"] == "approved" else "rejected"}


class TenantReadLog(CallLog):
    """tools-service's call log as these tests read it: a store call needs the tenant a request would set, so the
    read sets the one it names, as tools-service's own tests do."""

    async def for_thread(self, thread_id: str, *, tenant_id: str) -> list[GatewayCall]:
        with tenant_scope(tenant_id):
            return await super().for_thread(thread_id, tenant_id=tenant_id)


@dataclass
class Gateway:
    client: httpx.AsyncClient
    log: CallLog
    thread: str
    clock: Clock = field(default_factory=Clock)
    # What send_reply sent: the gateway's runner sends through this sender.
    mail: MemorySender = field(default_factory=MemorySender)
    decisions: Decisions = field(default_factory=Decisions)
    # Whose review rows the gateway checks a mint's approvers against.
    reviews: RecordedApprovals | None = None
    # The policy engine as the gateway asks it.
    opa: OpaClient | None = None
    # The team's approval rules as the gateway reads them.
    rules: WriteApprovals | None = None

    async def call(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        step: str,
        token: str | None = None,
        thread: str | None = None,
        service: str = "agents",
    ) -> httpx.Response:
        """`service` is who the service token names: the gateway takes the caller from it, not from the body."""
        return await self.client.post(
            "/v1/calls",
            headers={"Authorization": f"Bearer {service_token(service)}"},
            json={
                "tool": tool,
                "input": args,
                "key": step,
                "runContext": {"thread": thread or self.thread, "step": step, "act": "test"},
                "approvalToken": token,
            },
        )

    def token(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        step: str,
        approvers: list[str],
        ttl_s: int = 300,
        thread: str | None = None,
        key: str = REVIEW_KEY,
        now: float | None = None,
    ) -> str:
        binding = Binding(thread or self.thread, step, tool, input_hash(args), approvers)
        return mint(binding, key, ttl_s=ttl_s, now=now)


@asynccontextmanager
async def build_gateway(
    engine: AsyncEngine, *, platform: ServiceClient | None = None, own_requests: Any = None
) -> AsyncGenerator[Gateway]:
    """The gateway in process. `platform` is the client the runner's platform tools call (AI Risk faked at its HTTP
    edge, say); `own_requests` replaces the policy where everyone may decide their own request."""
    async with httpx.AsyncClient(base_url=OPA_URL) as opa_http:
        log, opa = TenantReadLog(engine), OpaClient(opa_http)
        clock = Clock()
        mail = MemorySender()
        decisions = Decisions()
        reviews, rules = RecordedApprovals(engine), write_approvals()
        runner = LocalToolRunner(load_catalog(SEED), mail, decisions=decisions)
        if platform is not None:
            runner.platform = platform  # pyright: ignore[reportAttributeAccessIssue]
        app = create_gateway_app(
            clock=clock.read,
            opa=opa,
            registry=ToolRegistry(load_catalog(SEED)),
            log=log,
            runner=runner,
            review_key=REVIEW_KEY,
            write_approvals=rules,
            review_approvals=reviews,
            own_requests=own_requests or OwnRequests(cast(Any, EveryoneDecides())),
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://gateway", auth=ServiceAuthHeader()
            ) as client,
        ):
            yield Gateway(client, log, new_id("gth"), clock, mail, decisions, reviews, opa, rules)


@pytest.fixture
def access_event() -> Callable[..., Any]:
    """tools-service's own builder of an access request's event, so a test sends what that service sends."""
    return review_events.access_event


@pytest.fixture
async def gateway(engine: AsyncEngine) -> AsyncIterator[Gateway]:
    async with build_gateway(engine) as built:
        yield built
