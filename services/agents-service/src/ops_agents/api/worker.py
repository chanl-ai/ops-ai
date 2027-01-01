"""The workflow runner's worker process: `python -m ops_agents.api.worker` (`make -C services/agents-service worker`).

It claims engine_work rows and runs v2 workflows (ops_engine.worker) with this service's adapters (engine_host.py),
and takes over a chat reply whose process died (chat_turns.py) on the chat runtime the API builds (open_runtime);
with no model configured it leaves turns to a worker that has one. It serves no HTTP. The API process keeps its own
sweeper and timer poller for v1 threads; v2 runs and chat turns are recovered here, by claiming a row whose claim
lapsed. Settings come from the environment as for the API:
OPS_DATABASE_URL, OPS_GATEWAY_URL, OPS_LEASE_TTL_SECONDS, OPS_ENGINE_POLL_SECONDS, OPS_ENGINE_CONCURRENCY.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AbstractContextManager, AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx

from ops_agents.activities.gateway import GatewayClient
from ops_agents.graphs.checkpointer import open_checkpointer
from ops_documents_client import DocumentsClient
from ops_email import MailSource
from ops_engine import default_registry
from ops_engine.ports import EnginePorts, Faults
from ops_engine.store import DefinitionStore, RunRow, RunStore
from ops_engine.worker import Worker, WorkerHost
from ops_files_client import FilesClient
from ops_identity import ServiceClient, collector_client
from ops_service_kit.logging import get_logger
from ops_service_kit.serve import Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store import background, isolation
from ops_store.audit import AUDIT_SCOPE
from ops_store.isolation import Isolation
from ops_store.outbox import run_relay
from ops_store.schema_version import require_current_schema

from ..store.api_key_copies import RESYNC_KEY as KEY_RESYNC_KEY
from ..store.background import BackgroundJobs, heartbeats
from ..store.cases import CaseStore
from ..store.engine import AsyncEngine, EngineTransactions, connect
from ..store.events import EventLog
from ..store.graphs import GraphStore
from ..store.leases import Leases
from ..store.mailboxes import MailboxRow
from ..store.outbox import outbox_relay
from ..store.tenancy import ENGINE_PASS
from ..store.tool_copies import RESYNC_KEY
from .acting_for import CallPeople, acting_for_tokens
from .ai_steps_gate import RunTeamRules
from .api_key_copy import keep_in_step as keep_keys_in_step
from .app import instance_owner, open_runtime, required_client, service_client
from .batches import start_forever as start_batches_forever
from .chat_turns import end_late, take_over
from .email_trigger import EmailTriggers
from .engine_agents import kernel_agents
from .engine_cases import RunCases
from .engine_documents import DocumentsExtractions, RunFileData
from .engine_host import (
    ApprovalMinter,
    GatewayExpressions,
    GatewayTools,
    KillAfterNode,
    RunEvents,
    RunReviews,
    ThreadLeases,
    assisted_reviews,
    refusals,
    rounds,
)
from .engine_resume import resume_link
from .engine_runs import WorkflowStarts
from .fencing import DeadRuns, ToolsFence
from .files_trigger import KEY as FILES_KEY
from .files_trigger import collect_forever as collect_files_forever
from .mailbox_gateway import mailbox_client, mailbox_source
from .platform_policies import PlatformPolicies
from .review_sla import PlatformReviewSla
from .schedule_clock import KEY as CLOCK_KEY
from .schedule_clock import ScheduleClock, keep_schedules_ticking
from .service_events import reminders
from .sweeper import reconcile_forever
from .task_type_seeds import StoredTaskTypes
from .tool_catalog_copy import keep_in_step

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"
# The tools client's limit, above any tool step's deadline (a code operation's run limit is at most a few minutes).
GATEWAY_TIMEOUT_S = 600.0

log = get_logger("ops_agents.api.worker")
# What the workflow worker's documents steps call: Extract from file and text (run), the read and its type (view),
# Purge (delete), Save typed values (edit, the corrections route).
DOCUMENTS_SCOPES = ("documents:view", "documents:run", "documents:delete", "documents:edit")


async def serve(settings: Settings, stop: asyncio.Event) -> None:
    db = connect(settings.database_url)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(db.dispose)
        gateway: GatewayClient | None = None
        http: httpx.AsyncClient | None = None
        if settings.gateway_url:
            # Longer than any step's deadline: the step's own deadline ends a call, not the client.
            http = httpx.AsyncClient(base_url=settings.gateway_url, timeout=GATEWAY_TIMEOUT_S)
            stack.push_async_callback(http.aclose)
            gateway = GatewayClient(required_client(settings, http, "tools", timeout=GATEWAY_TIMEOUT_S))
            # Each tool call acts for the run's starter, proven by a token platform-service signs.
            gateway.people = CallPeople.on(acting_for_tokens(settings, http), db)
        kb_http: httpx.AsyncClient | None = None
        if settings.kb_url:
            kb_http = httpx.AsyncClient(base_url=settings.kb_url, timeout=10)
            stack.push_async_callback(kb_http.aclose)
        tools = required_client(settings, http, "tools", timeout=30) if http is not None else None
        # The client a turn's budgets are asked with; without the models endpoint no budget holds.
        models: ServiceClient | None = None
        if settings.models is not None:
            try:
                models = ServiceClient.for_settings(settings, service="agents", audience="models")
            except ValueError as e:
                log.warning("no service signing key; agent steps run without budgets", extra={"error": str(e)})
            else:
                stack.push_async_callback(models.aclose)
        # Agent steps run kernel turns here; with no model configured they fail with that reason.
        agents = kernel_agents(
            settings,
            db,
            gateway=gateway,
            tools=tools,
            kb=required_client(settings, kb_http, "kb") if kb_http is not None else None,
            models=models,
        )
        saver = await stack.enter_async_context(open_checkpointer(settings.database_url))
        owner = f"worker:{instance_owner(settings.port)}"
        leases = Leases(
            db,
            owner=owner,
            ttl=settings.lease_ttl_seconds,
            # A takeover raises tools-service's fence first, as the v1 sweeper's does (E2c).
            on_takeover=ToolsFence(gateway, GraphStore(db)) if gateway else None,
            on_dead_run=DeadRuns(GraphStore(db)),
        )
        minter = ApprovalMinter(db, gateway) if gateway is not None else None
        if agents is not None:
            # An agent step's approved write is sent with a token minted the same way as an approval step's.
            agents.minter = minter
        # One kernel for agent steps and AI steps: an AI step's call is the agent port's prompt.
        ports = EnginePorts(tools=GatewayTools(gateway, minter), reviews=RunReviews(), agents=agents, prompts=agents)
        if kb_http is not None:
            from ops_agents.activities.knowledge import KbService  # noqa: PLC0415

            ports.knowledge = KbService(required_client(settings, kb_http, "kb"))
        # Start workflow steps: children in the parent run's team and mode, under the pass's tenant.
        ports.runs = WorkflowStarts(RunStore(EngineTransactions(db)), DefinitionStore(EngineTransactions(db)))
        # Open case and Add to case steps: the run's team's cases.
        ports.cases = RunCases(RunStore(EngineTransactions(db)), CaseStore(db))
        # Review steps that name a task type pin its published version as they pause.
        ports.task_types = StoredTaskTypes(db)
        if gateway is not None:
            ports.expressions = GatewayExpressions(gateway)
        if settings.documents_url:
            # Extract from file asks documents-service's extraction API as the run's team.
            # Purge steps remove what was read from a deleted file.
            documents = DocumentsClient.from_settings(settings, service="agents", scopes=list(DOCUMENTS_SCOPES))
            stack.push_async_callback(documents.aclose)
            ports.documents = DocumentsExtractions(documents, EngineTransactions(db))
            # Extract from text reads a document type's fields from the same service.
            ports.document_types = ports.documents
        if settings.files_url:
            # Save data on file steps record what was read on the file, as the run's team.
            file_data = FilesClient.from_settings(settings, service="agents", scopes=["files:edit"])
            stack.push_async_callback(file_data.aclose)
            ports.file_data = RunFileData(file_data, EngineTransactions(db))
        ports.faults = Faults(ignore_recorded=settings.engine_fault_ignore_recorded)
        if settings.engine_fault_kill_after_node:
            ports.hooks = KillAfterNode(settings.engine_fault_kill_after_node)
        # The workspace's review deadline, for a review step that expires and sets none (reviewSlaHours).
        review_sla = None
        platform_http: httpx.AsyncClient | None = None
        if settings.platform_url:
            platform_http = await stack.enter_async_context(
                httpx.AsyncClient(base_url=settings.platform_url, timeout=10)
            )
            review_sla = PlatformReviewSla(service_client(settings, platform_http, "platform"))
            if agents is not None:
                # Task assist writes a typed task's help as its step pauses, where the team turned it on.
                policies = PlatformPolicies(service_client(settings, platform_http, "platform"))
                ports.reviews = assisted_reviews(stack, db, agents, policies)
                # AI steps run only where the run's team allows them, masked unless it turned that off.
                agents.rules = RunTeamRules(db, policies)
        # The chat runtime, as the API builds it: a reply whose process died is continued here (chat_turns.py).
        rt, _ = await stack.enter_async_context(open_runtime(settings, engine=db, checkpointer=saver, owner=owner))
        chats = rt.graph_deps is not None
        host = WorkerHost(
            tx=EngineTransactions(db),
            registry=default_registry(),
            ports=ports,
            leases=ThreadLeases(leases),
            events=RunEvents(EventLog(db)),
            checkpointer=saver,
            run_scope=engine_pass,
            owner=owner,
            concurrency=settings.engine_concurrency,
            team_cap=settings.engine_team_cap,
            enter_run=enter_run,
            review_hours=review_sla.hours if review_sla is not None else None,
            remind=reminders(db),
            review_opened=rounds(db),
            answer_refused=refusals(db),
            turn=take_over(rt) if chats else None,
            end_turn=end_late(rt) if chats else None,
            turn_limit_s=settings.turn_deadline_seconds,
            resume_link=lambda run, waiting, seconds: resume_link(
                settings.session_token_key.get_secret_value(),
                tenant=run.tenant_id,
                team=run.team_id,
                run_id=run.id,
                waiting=waiting,
                seconds=seconds,
            ),
        )
        # The run reconciler beside the worker: runs nothing is behind are marked Stuck within a minute or so.
        reconciling = asyncio.create_task(
            reconcile_forever(
                EngineTransactions(db), stop, beats=heartbeats(db), every_s=settings.engine_reconcile_seconds
            )
        )
        stack.push_async_callback(lambda: asyncio.wait_for(reconciling, None))
        # Batches: each tick starts up to 50 of every tenant's pending rows, each in its own tenant and team.
        starting = asyncio.create_task(start_batches_forever(db, stop))
        stack.push_async_callback(lambda: asyncio.wait_for(starting, None))
        # The API key copy's resync reads platform-service's keys as this service (settings:view).
        key_reader = service_client(settings, platform_http, "platform") if platform_http is not None else None
        # Made before the supervisor, so its client closes after the collector on it is cancelled.
        watches = (
            FilesClient.from_settings(settings, service="agents", scopes=["files:view"]) if settings.files_url else None
        )
        if watches is not None:
            stack.push_async_callback(watches.aclose)
        # The lifespan's supervisor: every loop started below runs on it, its failure on /health/background.
        await stack.enter_async_context(background.supervisor())
        if tools is not None:
            # The tool catalogue copy's resync: a pass at start, then hourly, on the lifespan's supervisor.
            await background.start(
                keep_in_step(db, tools, stop=stop, beats=heartbeats(db)), key=RESYNC_KEY, store=heartbeats(db)
            )
        if key_reader is not None:
            # The API key copy's resync: a pass at start, then every minute.
            await background.start(
                keep_keys_in_step(db, key_reader, stop=stop, beats=heartbeats(db)),
                key=KEY_RESYNC_KEY,
                store=heartbeats(db),
            )
        # The schedule clock: each minute, every saved schedule on a live workflow (schedule_clock.py).
        clock = ScheduleClock(db, Leases(db, owner=owner, ttl=settings.lease_ttl_seconds))
        await background.start(keep_schedules_ticking(clock, stop, heartbeats(db)), key=CLOCK_KEY, store=heartbeats(db))
        # The audit entries of schedule saves and clears reach platform-service's audit log. With no internal endpoint
        # no relay runs, so the entries wait in the outbox until an install that has one starts it.
        audit_log = (
            ServiceClient.for_settings(
                settings, service="agents", audience="platform", scopes=[AUDIT_SCOPE], endpoint="platform_internal"
            )
            if settings.platform_internal is not None
            else None
        )
        # Unanswered questions and answers marked wrong reach kb-service's list the same way.
        knowledge = (
            ServiceClient.for_settings(settings, service="agents", audience="kb", scopes=["events:emit"])
            if settings.kb_url
            else None
        )
        if knowledge is not None:
            stack.push_async_callback(knowledge.aclose)
        targets = {name: to for name, to in (("platform", audit_log), ("kb", knowledge)) if to is not None}
        if targets:
            await background.start(
                run_relay(outbox_relay(db, targets), key="agents_relay", stop=stop, store=heartbeats(db)),
                key="agents_relay",
                store=heartbeats(db),
            )
        if watches is not None:
            # The Files changed trigger: each live workflow's watched folder, read after its cursor every 5 s.
            await background.start(collect_files_forever(db, watches, stop), key=FILES_KEY, store=heartbeats(db))
        listener = email_listener(settings, db, owner, stack)
        if listener is not None:
            listening = asyncio.create_task(keep_mail_listening(listener, stop, settings.email_poll_seconds))
            stack.push_async_callback(lambda: asyncio.wait_for(listening, None))
        log.info(
            "engine_worker_started",
            owner=owner,
            gateway=bool(gateway),
            agents=agents is not None,
            poll=settings.engine_poll_seconds,
        )
        # The workflow worker is a listed background process: its heartbeat is written from this loop.
        await Worker(host, background.Beat("workflow_worker", heartbeats(db))).run_forever(
            stop, settings.engine_poll_seconds
        )
    log.info("engine_worker_stopped", owner=owner)


def engine_pass(tenant_id: str) -> AbstractContextManager[Isolation]:
    """A claimed run's pass, in the tenant its row names, for every team until `enter_run` names the run's."""
    return isolation.tenant_wide(ENGINE_PASS, tenant_id=tenant_id)


def enter_run(run: RunRow) -> None:
    """The run's team for its pass, so a tool call's service token names it as a person's request would. Each pass is
    its own task, so the team set here is that run's alone; a run with no team stays tenant-wide."""
    if team := run.team_id:
        isolation.enter(isolation.tenant(), team, kind="worker")


async def keep_mail_listening(listener: EmailTriggers, stop: asyncio.Event, every_s: float) -> None:
    """Restarts the mail listener after a crash, through the same runner as the other loops."""

    async def once() -> int:
        await listener.run_forever(stop, every_s)
        return 0

    store = listener.beat.store if listener.beat is not None else background.LOCAL
    await background.run("mail_listener", once, stop=stop, store=store, every_s=every_s)


def email_listener(settings: Settings, db: AsyncEngine, owner: str, stack: AsyncExitStack) -> EmailTriggers | None:
    """The mailbox listener. Mailboxes are records connected on Channels > Email, so it runs whenever their mail can
    be read and stored: with a files-service (attachments go there first) and a tools-service (it reads IMAP with the
    mailbox's secret). Without either it logs why and reads nothing."""
    if not settings.files_url or not settings.gateway_url:
        log.warning("email_listener_off", reason="OPS_FILES_URL and OPS_GATEWAY_URL are both needed to read mailboxes")
        return None
    files = FilesClient.from_settings(settings, service="agents", scopes=["files:view", "files:create"])
    stack.push_async_callback(files.aclose)
    gateway = httpx.AsyncClient(base_url=settings.gateway_url, timeout=60)
    stack.push_async_callback(gateway.aclose)
    mail = mailbox_client(settings, gateway)

    def sources(mailbox: MailboxRow, folder: str) -> MailSource:
        return mailbox_source(settings, mailbox, folder, mail)

    triggers = EmailTriggers(
        db,
        sources,
        files,
        Leases(db, owner=owner, ttl=settings.lease_ttl_seconds),
        idle_seconds=settings.email_idle_seconds,
    )
    triggers.beat, triggers.starts.jobs = background.Beat("mail_listener", heartbeats(db)), BackgroundJobs(db)
    triggers.starts.fail_subject = settings.email_fault_fail_subject
    return triggers


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    # No port: the worker is its own work, and its process ends when that does.
    yield Parts(listeners=(), run=lambda stop: serve(settings, stop))


SERVICE = Service(
    name="agents-worker",
    build=build,
    endpoints=lambda settings: settings.identity_endpoints,
    keys=("session_token_key",),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
