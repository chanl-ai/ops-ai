"""The knowledge schedule: a beat that syncs each source when its schedule says, in the source's team, and queues the
reading job of every file an item still waits on, so an item is indexed even when documents-service's reading.finished
event never arrived. It only queues, so one team's documents never hold up another team's sync.

Every minute it reads each tenant's sources, of every kind, and syncs each one that is due by the one schedule rule
(ops_store.schedule): manual never, every N hours, daily at a time, or weekly on a day, in the schedule's time zone.
The sync takes the source's lease, so a manual sync, a rebuild and the beat, or two kb-service processes, never run
one source at once. A sync that failed is tried again after 15 minutes, then 30, then every hour, never later than
the schedule's next time. A paused source is not synced. One waiting for a reconnect is tried at the schedule's next
time.

It also starts the rebuild of every source whose items were split under other settings than it now has, which is how a
change of the default split (table rows) reaches the sources and items that already exist: a settings save starts a
rebuild itself, but a new default saves nothing. Each pass is safe to run again after a deploy killed a rebuild."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from ops_service_kit.errors import ApiError
from ops_service_kit.logging import get_logger
from ops_store import background, isolation

from . import questions
from .reading_jobs import ReadingJob
from .service import KnowledgeService, Who
from .store import questions as stored
from .store.knowledge import SourceGone, SourceRow

log = get_logger(__name__)

FIND_DUE = "background process: the knowledge schedule reads each tenant's tool sources to find the due ones"
FIND_REBUILD = (
    "background process: the knowledge schedule reads each tenant's sources and items to find those built under "
    "other settings"
)
FIND_READING = "background process: the knowledge schedule reads each tenant's items waiting for their file's reading"
FIND_STALE = "background process: the knowledge schedule ends each tenant's runs left running by a stopped process"
PURGE_WITHDRAWN = (
    "background process: the knowledge schedule deletes each tenant's pieces withdrawn past their retention"
)
PURGE_SCORES = "background process: the knowledge schedule deletes each tenant's cached rerank scores past their age"
EXPIRED_QUESTIONS = "background process: the knowledge schedule finds questions past 90 days"
REVIEW_DUE = "background process: the knowledge schedule finds each tenant's documents past their review date"
# Who the schedule's runs are started by.
SCHEDULE = "knowledge schedule"
# How long a withdrawn piece is kept after a newer version replaced it, as a knowledge snapshot is.
WITHDRAWN_KEPT = timedelta(days=30)
# How long a source is left alone after a rebuild from a settings change started on it. An item that cannot be rebuilt
# stays built under the old settings and would start a run on every pass; steps the pass itself just saved are new work.
REBUILD_AGAIN_AFTER = timedelta(hours=1)
# How many of a source's newest runs are read to find that rebuild.
RUNS_READ = 20


def due(service: KnowledgeService, s: SourceRow, now: datetime) -> bool:
    """A source not paused whose next sync (`KnowledgeService.next_sync`: its schedule, or a try again after a failed
    sync) has come, or one waiting for an admin to approve its site's host: its sync re-reads the host's state and
    runs once approved, so the source syncs as soon as it may, whatever its schedule."""
    if s.status == "paused":
        return False
    if dict(s.config or {}).get("waitingHosts"):
        return True
    when = service.next_sync(s, now)
    return when is not None and when <= now


async def run_due(service: KnowledgeService, now: datetime) -> list[str]:
    """Queues a sync of every source that is due, of every kind, each in its own team; returns the ids it queued. A
    source with a run queued or running is left to it. A tool source is read only where this service reads tools."""
    ran: list[str] = []
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(FIND_DUE, tenant_id=tenant):
            readable = [s for s in await service.store.sources(tenant) if s.type != "tool" or service.tools]
            sources: list[SourceRow] = []
            waiting = await service.store.running_sources(tenant)
            for s in readable:
                if str(s.id) in waiting:
                    continue
                # One source whose stored schedule no rule reads must not stop the others syncing.
                try:
                    if due(service, s, now):
                        sources.append(s)
                except Exception as e:
                    log.warning("kb_schedule_unreadable", source=s.id, error=type(e).__name__)
        for s in sources:
            with isolation.scope(tenant, str(s.team_id)):
                who = Who(tenant, SCHEDULE, str(s.team_id))
                try:
                    await service.scheduled_sync(who, s)
                    ran.append(str(s.id))
                except ApiError as e:
                    log.info("kb_schedule_skipped", source=s.id, code=e.code)
                except SourceGone:
                    log.info("kb_schedule_skipped", source=s.id, code="source_deleted")
    return ran


async def rebuilt_lately(service: KnowledgeService, tenant: str, s: SourceRow, now: datetime) -> bool:
    """Whether a rebuild from a settings change started on the source within REBUILD_AGAIN_AFTER."""
    runs = await service.store.runs(tenant, source_id=str(s.id), limit=RUNS_READ)
    return any(r.trigger == "settings" and r.started_at.astimezone(UTC) > now - REBUILD_AGAIN_AFTER for r in runs)


async def rebuild_stale(service: KnowledgeService) -> list[str]:
    """Settles the table rows default on each source once (`upgrade_split`: the marks every source gets on first sight,
    and the move of one still on the other side of the kill switch's steps), and queues the rebuild
    of each source with items split under other steps; returns the ids of the sources it started one on. Only the split
    counts here: a file read under another OCR mode is left for a save or a sync. A team has one rebuild started here
    at a time, whichever server's pass queued it: the next source, and a move, wait for a pass after it ended, so
    the syncs the team asks for meanwhile wait behind one rebuild and not behind them all; a mark alone does not wait.
    A rebuild waits too when no such item keeps a file to rebuild from. A source rebuilt from a settings change
    within REBUILD_AGAIN_AFTER waits, unless this pass saved new steps on it. A paused source is rebuilt: its items are
    split again from their stored readings and nothing is fetched. A run holding the source ends the attempt, and the
    next pass makes it again."""
    started: list[str] = []
    now = datetime.now(UTC)
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(FIND_REBUILD, tenant_id=tenant):
            sources = await service.store.sources(tenant)
            split = await service.split_keys(tenant)
            waiting = await service.store.running_sources(tenant)
            rebuilding = await service.store.teams_running(tenant, kind="rebuild", by=SCHEDULE)
        for s in sources:
            busy = str(s.id) in waiting or str(s.team_id) in rebuilding
            # One source whose stored settings no rule reads must not stop the others being rebuilt.
            try:
                change = service.split_upgrade(s)
                moves = change is not None and "settings" in change
                marks = change is not None and not moves
                stale = service.split_elsewhere(s, split.get(str(s.id), ()))
            except Exception as e:
                log.warning("kb_rebuild_unreadable", source=s.id, error=type(e).__name__)
                continue
            with isolation.scope(tenant, str(s.team_id)):
                rebuild = (moves or stale) and not busy and (moves or not await rebuilt_lately(service, tenant, s, now))
                if not (rebuild or marks):
                    continue
                try:
                    run = await service.upgrade_split(Who(tenant, SCHEDULE, str(s.team_id)), s, rebuild=rebuild)
                except ApiError as e:
                    log.info("kb_rebuild_skipped", source=s.id, code=e.code)
                    continue
                except SourceGone:
                    log.info("kb_rebuild_skipped", source=s.id, code="source_deleted")
                    continue
            if run is not None:
                started.append(str(s.id))
                rebuilding.add(str(s.team_id))
    return started


async def queue_readings(service: KnowledgeService) -> int:
    """Queues the reading job of each file items still wait on; the number queued."""
    if service.readings is None:
        return 0
    queued = 0
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(FIND_READING, tenant_id=tenant):
            waiting: dict[str, set[str]] = {}
            for i in await service.store.reading_items(tenant):
                waiting.setdefault(str(i.team_id), set()).add(ReadingJob(i.file_id).key)
        for team, keys in sorted(waiting.items()):
            with isolation.scope(tenant, team):
                queued += len((await service.queue_readings(Who(tenant, SCHEDULE, team), sorted(keys))).added)
    return queued


async def end_stale_runs(service: KnowledgeService, now: datetime) -> int:
    """Ends rebuilds and syncs a stopped process left marked running, saying why; the number ended."""
    ended = 0
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(FIND_STALE, tenant_id=tenant):
            ended += await service.store.end_stale_runs(
                tenant, reason="Stopped when the service stopped; sync again to finish."
            )
            lost = await service.store.end_lost_jobs(tenant)
            sources = await service.store.sources(tenant, lost) if lost else []
        for s in sources:
            with isolation.scope(tenant, str(s.team_id)):
                await service.settle_run(Who(tenant, SCHEDULE, str(s.team_id)), s, "failed", activate=False)
        ended += len(lost)
    return ended


async def purge_withdrawn(service: KnowledgeService, now: datetime) -> int:
    """Deletes the pieces newer versions withdrew more than WITHDRAWN_KEPT ago; the number deleted."""
    deleted = 0
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(PURGE_WITHDRAWN, tenant_id=tenant):
            deleted += await service.store.purge_withdrawn(tenant, before=now - WITHDRAWN_KEPT)
    return deleted


async def purge_scores(service: KnowledgeService, now: datetime) -> int:
    """Deletes the cached rerank scores older than the service's scores_kept (settings.kb_scores_kept_days); the number
    deleted."""
    deleted = 0
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(PURGE_SCORES, tenant_id=tenant):
            deleted += await service.store.purge_scores(tenant, before=now - service.scores_kept)
    return deleted


async def queue_review_due(service: KnowledgeService, now: datetime) -> int:
    """Queues the daily job of each team with a document past its review date; the number queued."""
    queued = 0
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(REVIEW_DUE, tenant_id=tenant):
            teams = {str(i.team_id) for i in await service.store.review_due(tenant, now.date())}
        for team in sorted(teams):
            with isolation.scope(tenant, team):
                queued += await service.queue_review_due(tenant, team, now)
    return queued


async def queue_expired_questions(service: KnowledgeService, now: datetime) -> int:
    """Queues the daily job of each team with a question past its 90 days; the number queued."""
    queued = 0
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for tenant in await service.store.tenants():
        with isolation.tenant_wide(EXPIRED_QUESTIONS, tenant_id=tenant):
            teams = await stored.teams_with_expired(service.store, tenant, now - questions.KEPT)
        for team in teams:
            with isolation.scope(tenant, team):
                queued += await service.store.queue_daily(
                    tenant, team, kind=questions.EXPIRE_JOB, since=day.timestamp(), jobs=service.jobs
                )
    return queued


async def keep_syncing(service: KnowledgeService, stop: asyncio.Event) -> None:
    """The listed `knowledge_schedule` process: one pass a minute through the shared runner, which reports it on
    /health/background and backs off after a failed pass."""

    async def once() -> int:
        now = datetime.now(UTC)
        synced = len(await run_due(service, now))
        settled = await queue_readings(service) + await end_stale_runs(service, now)
        rebuilt = len(await rebuild_stale(service)) + await queue_review_due(service, now)
        rebuilt += await queue_expired_questions(service, now)
        return synced + settled + rebuilt + await purge_withdrawn(service, now) + await purge_scores(service, now)

    await background.run("knowledge_schedule", once, stop=stop, store=background.LOCAL)
