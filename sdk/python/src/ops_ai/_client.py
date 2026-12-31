"""`OpsAI` and `AsyncOpsAI`: the core nouns by name, the Apps area in the screen's words (`apps`, `credentials`,
`accounts`, `tools`, `resources`, `usage`), `raw` for every other public operation.

from ops_ai import OpsAI

ops = OpsAI(api_key="ok_...", base_url="https://ops.example.com", team="team_claims")
for agent in ops.agents.list():
    print(agent["name"])
run = ops.runs.start("wf_card_dispute", input={"account": "123"})
done = ops.runs.wait(run["runId"])        # returns when the run ends or stops at a human task
if done.get("taskId"):
    ops.tasks.decide(done["taskId"], "approve")
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, replace
from typing import Any, Self, cast

import httpx

from ._agents import Agent, Agents, AsyncAgent, AsyncAgents, based
from ._chat import AsyncChat, Chat
from ._config import Config, Session, login_config
from ._generated.agents.operations import AsyncOperations as AsyncAgentsOps
from ._generated.agents.operations import Operations as AgentsOps
from ._generated.documents.operations import AsyncOperations as AsyncDocumentsOps
from ._generated.documents.operations import Operations as DocumentsOps
from ._generated.files.operations import AsyncOperations as AsyncFilesOps
from ._generated.files.operations import Operations as FilesOps
from ._generated.kb.operations import OPERATIONS as KB_OPERATIONS
from ._generated.kb.operations import AsyncOperations as AsyncKbOps
from ._generated.kb.operations import Operations as KbOps
from ._generated.platform.operations import AsyncOperations as AsyncPlatformOps
from ._generated.platform.operations import Operations as PlatformOps
from ._generated.tools.operations import AsyncOperations as AsyncToolsOps
from ._generated.tools.operations import Operations as ToolsOps
from ._models import AsyncModels, Models
from ._transport import AsyncTransport, Transport, _headers, _result, iter_pages, iter_pages_async, page_items
from ._words import (
    Accounts,
    Apps,
    AsyncAccounts,
    AsyncApps,
    AsyncCredentials,
    AsyncEgress,
    AsyncMe,
    AsyncPolicies,
    AsyncResources,
    AsyncSecrets,
    AsyncTools,
    AsyncUsage,
    AsyncWatches,
    AsyncWritten,
    Credentials,
    Egress,
    Me,
    Policies,
    Resources,
    Secrets,
    Tools,
    Usage,
    Watches,
    Written,
)
from ._workflows import AsyncWorkflows, Workflows
from .errors import OpsError, RunFailed
from .templates import AsyncTemplates, Templates

# A run is over in these states; `waiting` means it stopped at a step that waits on a person or another system.
TERMINAL = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True)
class Noun:
    """Which generated operation each verb of a resource calls. One table, read by both clients."""

    service: str
    list: str | None = None
    get: str | None = None
    create: str | None = None
    paged: bool = True  # False: the list is one array, whatever the query


NOUNS: dict[str, Noun] = {
    "teams": Noun("platform", list="teams_list"),
    "agents": Noun("agents", list="agents_list", get="agents_get", create="agents_create"),
    "workflows": Noun("agents", list="workflows_list", get="workflows_get"),
    "threads": Noun("agents", list="threads_list", get="threads_state", create="threads_create"),
    "cases": Noun("agents", list="cases_list", get="cases_get", create="cases_open"),
    "tools": Noun("tools", list="tool_modules_list", get="tool_modules_get"),
    "knowledge": Noun(
        "kb",
        list="knowledge_bases_list",
        get="knowledge_bases_get",
        create="knowledge_bases_create",
    ),
    "files": Noun("files", list="files_list", get="files_get"),
    "runs": Noun("agents", list="runs_list_engine", get="runs_get_engine"),
    "tasks": Noun("agents", list="tasks_list", get="tasks_get_review"),
    "skills": Noun("agents", list="skills_list", get="skills_get", create="skills_create"),
    "guardrails": Noun("agents", list="guardrails_list", get="guardrails_get"),
    "widgets": Noun("agents", list="widgets_list", get="widgets_get"),
    "case_types": Noun("agents", list="cases_list_types", get="cases_get_type"),
    "task_types": Noun("agents", list="tasks_list_types", get="tasks_get_type"),
}


def _with_task(run: dict[str, Any]) -> dict[str, Any]:
    """A waiting run's human task, as `taskId`, so the next call is `tasks.decide`."""
    waiting = run.get("waiting") or {}
    task = (waiting.get("payload") or {}).get("review_id")
    return {**run, "taskId": task} if task else run


def _ended(run: dict[str, Any], check: bool) -> dict[str, Any]:
    if check and run["status"] == "failed":
        raise RunFailed(run)
    return _with_task(run)


def _upload_meta(name: str, content: bytes, mime: str, purpose: str) -> tuple[dict[str, Any], str]:
    digest = hashlib.sha256(content).hexdigest()
    meta = {"name": name, "size": len(content), "mime": mime, "purpose": purpose, "digest": digest}
    # The key names the whole upload, not only its bytes: the same bytes under another name or purpose are another
    # upload, which the files service refuses under a key it has seen.
    key = hashlib.sha256(f"{digest}\n{purpose}\n{mime}\n{name}".encode()).hexdigest()
    return meta, f"sdk-{key[:32]}"


class Raw:
    """Every public operation, by service and operationId: `ops.raw.agents.agents_list(page=2)`."""

    def __init__(self, t: Transport) -> None:
        self._t = t
        self.platform, self.agents, self.tools = PlatformOps(t), AgentsOps(t), ToolsOps(t)
        self.kb, self.files, self.documents = KbOps(t), FilesOps(t), DocumentsOps(t)


class AsyncRaw:
    def __init__(self, t: AsyncTransport) -> None:
        self._t = t
        self.platform, self.agents, self.tools = AsyncPlatformOps(t), AsyncAgentsOps(t), AsyncToolsOps(t)
        self.kb, self.files, self.documents = AsyncKbOps(t), AsyncFilesOps(t), AsyncDocumentsOps(t)


class Resource:
    def __init__(self, raw: Raw, noun: Noun) -> None:
        self._raw, self._noun = raw, noun

    def _op(self, verb: str) -> Any:
        op_id = getattr(self._noun, verb)
        if not op_id:
            raise AttributeError(f"{verb} is not offered here; use ops.raw.{self._noun.service}")
        return getattr(getattr(self._raw, self._noun.service), op_id)

    def list(self, **query: Any) -> Iterator[Any]:
        """Every item, page after page, whichever paging the route uses."""
        call = self._op("list")
        return iter_pages(call, **query) if self._noun.paged else iter(page_items(call(**query))[0])

    def get(self, id: str) -> Any:
        return self._op("get")(id)

    def create(self, body: Any) -> Any:
        return self._op("create")(body)


async def _once(call: Any, query: dict[str, Any]) -> AsyncIterator[Any]:
    for item in page_items(await call(**query))[0]:
        yield item


class Threads(Resource):
    def inbox(self, thread_id: str) -> Any:
        """A thread's channel messages. A person who cannot read the thread gets NotFound, as for another team's."""
        return self._raw.agents.threads_get_inbox(thread_id)


class AsyncResource:
    def __init__(self, raw: AsyncRaw, noun: Noun) -> None:
        self._raw, self._noun = raw, noun

    def _op(self, verb: str) -> Any:
        op_id = getattr(self._noun, verb)
        if not op_id:
            raise AttributeError(f"{verb} is not offered here; use ops.raw.{self._noun.service}")
        return getattr(getattr(self._raw, self._noun.service), op_id)

    def list(self, **query: Any) -> AsyncIterator[Any]:
        call = self._op("list")
        return iter_pages_async(call, **query) if self._noun.paged else _once(call, query)

    async def get(self, id: str) -> Any:
        return await self._op("get")(id)

    async def create(self, body: Any) -> Any:
        return await self._op("create")(body)


class AsyncThreads(AsyncResource):
    async def inbox(self, thread_id: str) -> Any:
        return await self._raw.agents.threads_get_inbox(thread_id)


# What a skill's draft holds, as `skills.save_draft` and a skill file name them.
SKILL_KEYS = (
    "name",
    "useWhen",
    "loading",
    "instructions",
    "toolIds",
    "knowledgeBases",
    "guardrails",
    "refusal",
    "inputs",
    "parts",
    "notWhen",
    "steps",
    "exit",
    "returns",
    "success",
)


def _reference_query(search: str, **query: Any) -> dict[str, Any]:
    return {k: v for k, v in {"search": search or None, **query}.items() if v is not None}


class Skills(Resource):
    def save_draft(self, id: str, fields: dict[str, Any], *, note: str = "", base: dict[str, Any] | None = None) -> Any:
        """Saves `fields` (any of SKILL_KEYS) as the skill's draft. `base` is the skill as last read, naming the copy
        the change was made on; left out, the skill is read first. A save from an older copy is refused with
        `stale_base`."""
        read = base if base and base.get("digest") else self.get(id)
        body = {k: fields[k] for k in SKILL_KEYS if k in fields}
        return self._raw.agents.skills_save_draft(id, based({**body, "note": note}, read))

    def publish(self, id: str, *, note: str = "") -> Any:
        """Asks to publish the newest draft. A skill that cannot be published is refused with `cannot_request`, and
        the error's details name each problem and the step it is on."""
        return self._raw.agents.skills_request_publish(id, {"note": note})

    def references(self, search: str = "", *, for_skill: str, **query: Any) -> Any:
        """What the skill's steps can mention with @, grouped by kind. `ids` (`kind:id` each) answers the labels of
        what a saved text names."""
        return self._raw.agents.agents_references_search(for_skill=for_skill, **_reference_query(search, **query))


class AsyncSkills(AsyncResource):
    async def save_draft(
        self, id: str, fields: dict[str, Any], *, note: str = "", base: dict[str, Any] | None = None
    ) -> Any:
        read = base if base and base.get("digest") else await self.get(id)
        body = {k: fields[k] for k in SKILL_KEYS if k in fields}
        return await self._raw.agents.skills_save_draft(id, based({**body, "note": note}, read))

    async def publish(self, id: str, *, note: str = "") -> Any:
        return await self._raw.agents.skills_request_publish(id, {"note": note})

    async def references(self, search: str = "", *, for_skill: str, **query: Any) -> Any:
        return await self._raw.agents.agents_references_search(for_skill=for_skill, **_reference_query(search, **query))


class Runs(Resource):
    def start(self, workflow_id: str, *, input: dict[str, Any] | None = None, **fields: Any) -> Any:
        """Starts a run of the workflow's current version; `fields` takes `version`, `runKey` and `mode`."""
        return self._raw.agents.runs_start_engine({"workflowId": workflow_id, "input": input or {}, **fields})

    def wait(
        self, run_id: str, *, timeout: float = 600.0, interval: float = 1.0, check: bool = False
    ) -> dict[str, Any]:
        """The run once it has ended or stopped at a human task (then `taskId` names the task). `check=True` raises
        RunFailed for a failed run instead of returning it."""
        deadline = time.monotonic() + timeout
        while True:
            run = self._raw.agents.runs_get_engine(run_id)
            if run["status"] in TERMINAL or run["status"] == "waiting":
                return _ended(run, check)
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run_id} is still {run['status']} after {timeout:.0f}s")
            time.sleep(interval)

    def stream(self, run_id: str, *, after: str | None = None) -> Iterator[dict[str, Any]]:
        """The run's events as they happen, until it ends or waits."""
        return self._raw.agents.runs_engine_events(run_id, after=after, follow=True)

    def cancel(self, run_id: str) -> Any:
        return self._raw.agents.runs_cancel_engine(run_id)

    def retry(self, run_id: str) -> Any:
        """Queues a Stuck run again from its last recorded step; nothing it sent is sent again."""
        return self._raw.agents.runs_retry_engine(run_id)

    def redrive(self, run_id: str) -> Any:
        """Queues a Failed or Stuck run again from its failed step, on the version it started on."""
        return self._raw.agents.runs_redrive_engine(run_id)

    def bulk(self, action: str, **filter: Any) -> Any:
        """Redrives (`action="redrive"`) or cancels (`"cancel"`) every run the filter matches: workflowId, kind, code,
        createdFrom, createdTo. Returns the runs changed and those skipped."""
        return self._raw.agents.runs_bulk_engine(cast(Any, {"action": action, "filter": filter}))

    def run_set_aside_email(self, event_id: str) -> Any:
        """Starts the run of an email the mailbox listener set aside, under the email's own run key."""
        return self._raw.agents.runs_set_aside_email(event_id)


class AsyncRuns(AsyncResource):
    async def start(self, workflow_id: str, *, input: dict[str, Any] | None = None, **fields: Any) -> Any:
        body = {"workflowId": workflow_id, "input": input or {}, **fields}
        return await self._raw.agents.runs_start_engine(body)

    async def wait(
        self, run_id: str, *, timeout: float = 600.0, interval: float = 1.0, check: bool = False
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            run = await self._raw.agents.runs_get_engine(run_id)
            if run["status"] in TERMINAL or run["status"] == "waiting":
                return _ended(run, check)
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run_id} is still {run['status']} after {timeout:.0f}s")
            await asyncio.sleep(interval)

    async def stream(self, run_id: str, *, after: str | None = None) -> AsyncIterator[dict[str, Any]]:
        return await self._raw.agents.runs_engine_events(run_id, after=after, follow=True)

    async def cancel(self, run_id: str) -> Any:
        return await self._raw.agents.runs_cancel_engine(run_id)

    async def retry(self, run_id: str) -> Any:
        """Queues a Stuck run again from its last recorded step; nothing it sent is sent again."""
        return await self._raw.agents.runs_retry_engine(run_id)

    async def redrive(self, run_id: str) -> Any:
        """Queues a Failed or Stuck run again from its failed step, on the version it started on."""
        return await self._raw.agents.runs_redrive_engine(run_id)

    async def bulk(self, action: str, **filter: Any) -> Any:
        """Redrives (`action="redrive"`) or cancels (`"cancel"`) every run the filter matches: workflowId, kind, code,
        createdFrom, createdTo. Returns the runs changed and those skipped."""
        return await self._raw.agents.runs_bulk_engine(cast(Any, {"action": action, "filter": filter}))

    async def run_set_aside_email(self, event_id: str) -> Any:
        """Starts the run of an email the mailbox listener set aside, under the email's own run key."""
        return await self._raw.agents.runs_set_aside_email(event_id)


class Jobs:
    """Background jobs of every service, as the Jobs page lists them. A retry or cancel is sent once and never tried
    again on its own: after an error, read the job before asking again."""

    def __init__(self, raw: Raw) -> None:
        self._raw = raw

    def list(self, **filters: Any) -> Any:
        """One page, newest first: `state`, `kind`, `team` ("all" for every team), `since`, `search`, `page`,
        `page_size`. `unreachable` names the services that did not answer, whose jobs are missing."""
        return self._raw.platform.jobs_list(**filters)

    def counts(self) -> Any:
        """The acting team's running and stuck jobs, and those that failed in the last 24 hours."""
        return self._raw.platform.jobs_counts()

    def get(self, job_id: str) -> Any:
        return self._raw.platform.jobs_get(job_id)

    def retry(self, job_id: str) -> Any:
        """Tries a failed or stuck job again; answers the job as it is now."""
        return self._raw.platform.jobs_retry(job_id)

    def cancel(self, job_id: str) -> Any:
        """Stops a job that has not ended; answers the job as it is now."""
        return self._raw.platform.jobs_cancel(job_id)


class AsyncJobs:
    """`Jobs`, awaited."""

    def __init__(self, raw: AsyncRaw) -> None:
        self._raw = raw

    async def list(self, **filters: Any) -> Any:
        return await self._raw.platform.jobs_list(**filters)

    async def counts(self) -> Any:
        return await self._raw.platform.jobs_counts()

    async def get(self, job_id: str) -> Any:
        return await self._raw.platform.jobs_get(job_id)

    async def retry(self, job_id: str) -> Any:
        return await self._raw.platform.jobs_retry(job_id)

    async def cancel(self, job_id: str) -> Any:
        return await self._raw.platform.jobs_cancel(job_id)


class Tasks(Resource):
    """Human tasks. The API calls them reviews (`reviews_*`); the console and this SDK say task."""

    def decide(self, task_id: str, decision: str, *, reason: str | None = None, **fields: Any) -> Any:
        """Sends one of the actions the task offers. The approval token is the server's to issue; nothing here makes
        one."""
        body = {"decision": decision, **({"reason": reason} if reason else {}), **fields}
        return self._raw.agents.tasks_decide(task_id, body)

    def approve(
        self,
        task_id: str,
        *,
        decision: str = "approved",
        password: str | None = None,
        reason: str | None = None,
        approval_id: str | None = None,
    ) -> Any:
        """Approves a task, such as a write an agent's chat held (`decision` is the action the task offers; a task that
        declares none is approved with "approved"). A write asks the approver to confirm it is them
        first; given the approver's `password`, the step-up is made and the approval retried. `approval_id` (the
        task's `approvalId`) names the approval meant: 409 `approval_changed` when it is no longer the task's latest,
        409 `already_decided` when the latest was decided otherwise; the same decision again answers 200."""
        named = {"approvalId": approval_id} if approval_id else {}
        try:
            return self.decide(task_id, decision, reason=reason, **named)
        except OpsError as exc:
            if exc.code != "step_up_required" or password is None:
                raise
        minted = self._raw.platform.auth_step_up({"password": password})
        return self.decide(task_id, decision, reason=reason, stepUpToken=str(minted.get("token") or ""), **named)


class AsyncTasks(AsyncResource):
    async def decide(self, task_id: str, decision: str, *, reason: str | None = None, **fields: Any) -> Any:
        body = {"decision": decision, **({"reason": reason} if reason else {}), **fields}
        return await self._raw.agents.tasks_decide(task_id, body)

    async def approve(
        self,
        task_id: str,
        *,
        decision: str = "approved",
        password: str | None = None,
        reason: str | None = None,
        approval_id: str | None = None,
    ) -> Any:
        named = {"approvalId": approval_id} if approval_id else {}
        try:
            return await self.decide(task_id, decision, reason=reason, **named)
        except OpsError as exc:
            if exc.code != "step_up_required" or password is None:
                raise
        minted = await self._raw.platform.auth_step_up({"password": password})
        token = str(minted.get("token") or "")
        return await self.decide(task_id, decision, reason=reason, stepUpToken=token, **named)


class Files(Resource):
    def __init__(self, raw: Raw, noun: Noun) -> None:
        super().__init__(raw, noun)
        self.watches = Watches(raw)
        self.written = Written(raw)

    def upload(
        self,
        name: str,
        content: bytes,
        *,
        mime: str,
        purpose: str,
        transport: Transport,
        idempotency_key: str | None = None,
    ) -> Any:
        """Uploads bytes the way the console does: a ticket, the bytes, then complete. The same bytes again answer
        the file already stored, unless the caller names its own key: a caller that deletes its files after each
        run names a key per run, so a later run is not answered with a file it deleted."""
        meta, key = _upload_meta(name, content, mime, purpose)
        ticket = self._raw.files.files_create_upload(meta, idempotency_key=idempotency_key or key)
        try:
            if ticket.get("uploadUrl"):
                headers = {**_headers(transport.config, {}), **(ticket.get("headers") or {})}
                put = transport.http.put(ticket["uploadUrl"], headers=headers, content=content)
                if put.status_code != 409:  # 409: an earlier call stored these bytes under the same key
                    _result(put)
            done = self._raw.files.files_complete_upload(ticket["fileId"])
        except OpsError as e:
            e.file_id = str(ticket["fileId"])
            raise
        return done.get("file") or done


class AsyncFiles(AsyncResource):
    def __init__(self, raw: AsyncRaw, noun: Noun) -> None:
        super().__init__(raw, noun)
        self.watches = AsyncWatches(raw)
        self.written = AsyncWritten(raw)

    async def upload(
        self,
        name: str,
        content: bytes,
        *,
        mime: str,
        purpose: str,
        transport: AsyncTransport,
        idempotency_key: str | None = None,
    ) -> Any:
        meta, key = _upload_meta(name, content, mime, purpose)
        ticket = await self._raw.files.files_create_upload(meta, idempotency_key=idempotency_key or key)
        try:
            if ticket.get("uploadUrl"):
                headers = {**_headers(transport.config, {}), **(ticket.get("headers") or {})}
                put = await transport.http.put(ticket["uploadUrl"], headers=headers, content=content)
                if put.status_code != 409:
                    _result(put)
            done = await self._raw.files.files_complete_upload(ticket["fileId"])
        except OpsError as e:
            e.file_id = str(ticket["fileId"])
            raise
        return done.get("file") or done


def _without_none(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


class Knowledge(Resource):
    def search(self, body: dict[str, Any]) -> Any:
        return self._raw.kb.knowledge_bases_search(body)

    def add_base(self, name: str, *, owner: str | None = None, **fields: Any) -> Any:
        """A knowledge base, as Knowledge > New knowledge base makes one."""
        body = _without_none({"name": name, "owner": owner, **fields})
        return self._raw.kb.knowledge_bases_create(body)

    def add_source(self, name: str, kb_ids: list[str], *, type: str = "push", **fields: Any) -> Any:
        """A source feeding the given knowledge bases. A `push` source takes items through `push`."""
        return self._raw.kb.sources_create({"type": type, "name": name, "kbIds": kb_ids, **fields})

    def add_page(self, kb_id: str, title: str, text: str) -> Any:
        """A written page; the same title saves a new version."""
        return self._raw.kb.knowledge_bases_add_page(kb_id, {"title": title, "text": text})

    def push(self, source_id: str, name: str, *, title: str, text: str, **fields: Any) -> Any:
        """Puts one item into a push source. The same name and text again answers `unchanged`."""
        return self._raw.kb.sources_put_item(source_id, {"name": name, "title": title, "text": text, **fields})

    def refresh(self, kb_id: str, *, failed_only: bool = False) -> dict[str, Any]:
        """Syncs every source of the base (`failed_only`: reads only its failed documents again). `runs` holds the run
        of each source it synced; `skipped`, each it could not sync now, with the `reason`."""
        op = KB_OPERATIONS["knowledge_bases_retry_failed" if failed_only else "knowledge_bases_refresh"]
        answer = self._raw._t.call("kb", op, {"kb_id": kb_id}, {}, {}, None, whole=True)
        return {"runs": answer["data"], "skipped": answer.get("skipped", [])}

    def text(self, item_id: str, *, page: int | None = None) -> Any:
        """What was read from one page of a document's file (the first unless `page` is given), by section, each
        paragraph with its places on the page, and every page's summary."""
        return self._raw.kb.items_get_text(item_id, page=page)

    def card(self, item_id: str) -> Any:
        """A document's card: its type, author and date, a summary, and the claims it makes, each with the page that
        states it. `status` is `none` with a `reason` when no card was written for the current version."""
        return self._raw.kb.items_get_card(item_id)


class AsyncKnowledge(AsyncResource):
    async def search(self, body: dict[str, Any]) -> Any:
        return await self._raw.kb.knowledge_bases_search(body)

    async def add_base(self, name: str, *, owner: str | None = None, **fields: Any) -> Any:
        return await self._raw.kb.knowledge_bases_create(_without_none({"name": name, "owner": owner, **fields}))

    async def add_source(self, name: str, kb_ids: list[str], *, type: str = "push", **fields: Any) -> Any:
        return await self._raw.kb.sources_create({"type": type, "name": name, "kbIds": kb_ids, **fields})

    async def add_page(self, kb_id: str, title: str, text: str) -> Any:
        return await self._raw.kb.knowledge_bases_add_page(kb_id, {"title": title, "text": text})

    async def push(self, source_id: str, name: str, *, title: str, text: str, **fields: Any) -> Any:
        return await self._raw.kb.sources_put_item(source_id, {"name": name, "title": title, "text": text, **fields})

    async def refresh(self, kb_id: str, *, failed_only: bool = False) -> dict[str, Any]:
        op = KB_OPERATIONS["knowledge_bases_retry_failed" if failed_only else "knowledge_bases_refresh"]
        answer = await self._raw._t.call("kb", op, {"kb_id": kb_id}, {}, {}, None, whole=True)
        return {"runs": answer["data"], "skipped": answer.get("skipped", [])}

    async def text(self, item_id: str, *, page: int | None = None) -> Any:
        return await self._raw.kb.items_get_text(item_id, page=page)

    async def card(self, item_id: str) -> Any:
        return await self._raw.kb.items_get_card(item_id)


class OpsAI:
    """The synchronous client. It acts as the credential it is given and reads nothing else: not OPS_* variables, not
    the saved login. Make one with `OpsAI(api_key=..., base_url=...)`, `OpsAI.from_login()` (the login `opsai login`
    saved), `OpsAI.sign_in(email, password, base_url=...)` or, for the routes that need no credential,
    `OpsAI.anonymous(base_url)`."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        access_token: str | None = None,
        session: Session | None = None,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        config = Config.explicit(
            api_key=api_key,
            access_token=access_token,
            session=session,
            base_url=base_url,
            team=team,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
        )
        self._setup(config, http)

    def _refresh_held(self) -> int:
        """`Transport.refresh_held`, for `opsai logout`."""
        return self._t.refresh_held()

    def _setup(self, config: Config, http: httpx.Client | None) -> None:
        self.config = config
        self._t = Transport(self.config, http)
        self.raw = Raw(self._t)
        self.teams, self.cases = (Resource(self.raw, NOUNS[n]) for n in ("teams", "cases"))
        self.threads = Threads(self.raw, NOUNS["threads"])
        self.skills = Skills(self.raw, NOUNS["skills"])
        self.guardrails, self.widgets, self.case_types, self.task_types = (
            Resource(self.raw, NOUNS[n]) for n in ("guardrails", "widgets", "case_types", "task_types")
        )
        self.knowledge = Knowledge(self.raw, NOUNS["knowledge"])
        self.files = Files(self.raw, NOUNS["files"])
        self.runs = Runs(self.raw, NOUNS["runs"])
        self.jobs = Jobs(self.raw)
        self.tasks = Tasks(self.raw, NOUNS["tasks"])
        self.agents = Agents(self.raw)
        self.workflows = Workflows(self.raw, self.runs)
        # The Apps area in the screen's words.
        self.apps = Apps(self.raw)
        self.credentials = Credentials(self.raw, self.apps)
        self.accounts = Accounts(self.raw, self.apps)
        self.tools = Tools(self.raw, self.apps, Resource(self.raw, NOUNS["tools"]))
        self.secrets = Secrets(self.raw)
        self.egress = Egress(self.raw)
        self.policies = Policies(self.raw)
        self.resources = Resources(self.raw)
        self.templates = Templates(self.raw)
        self.usage = Usage(self.raw)
        self.me = Me(self.raw)
        # The chat screen's routes and the model settings', which the generated layer does not hold.
        self.chat = Chat(self.raw)
        self.models = Models(self.raw)

    @classmethod
    def _from_config(cls, config: Config, http: httpx.Client | None = None) -> Self:
        client = cls.__new__(cls)
        client._setup(config, http)
        return client

    @classmethod
    def from_login(
        cls,
        profile: str | None = None,
        *,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.Client | None = None,
    ) -> Self:
        """A client acting as the login `opsai login` saved (`profile`, else the file's current one). A person's login
        renews its token when it lapses and keeps the new pair in the file. Raises MissingCredential when none is
        saved. A profile marked `"anonymous": true` holds no credential and sends only its team, for a local dev-auth
        stack; every address it reaches must be this machine's, or MissingCredential is raised."""
        config = login_config(
            profile, base_url=base_url, team=team, services=services, timeout=timeout, max_retries=max_retries
        )
        return cls._from_config(config, http)

    @classmethod
    def anonymous(
        cls,
        base_url: str,
        *,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.Client | None = None,
    ) -> Self:
        """A client that sends no credential and no team, for the routes that need none (sign-in). A caller that
        brings its own `http` client carries the credential there."""
        config = Config.public(base_url, services=services, timeout=timeout, max_retries=max_retries)
        return cls._from_config(config, http)

    @classmethod
    def sign_in(
        cls,
        email: str,
        password: str,
        *,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.Client | None = None,
    ) -> Self:
        """A client acting as a person, from their email and password. A session carries the teams the person was in
        when it was made, so sign in again after joining a team."""
        public = cls.anonymous(base_url or "", services=services, timeout=timeout, max_retries=max_retries, http=http)
        try:
            answer = public.raw.platform.auth_sign_in({"email": email, "password": password})
        finally:
            public.close()
        tokens = Session(answer["token"], answer["refreshToken"])
        config = Config.explicit(
            access_token=answer["token"],
            session=tokens,
            base_url=base_url,
            team=team,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
        )
        return cls._from_config(config, http)

    def upload(self, name: str, content: bytes, *, mime: str, purpose: str, idempotency_key: str | None = None) -> Any:
        return self.files.upload(
            name, content, mime=mime, purpose=purpose, transport=self._t, idempotency_key=idempotency_key
        )

    def agent(self, id: str) -> Agent:
        """A handle on one agent: `agent("question")` asks it and keeps the conversation on one thread, and it has
        `publish`, `update`, `spec` and `apply_spec` for the agent itself."""
        return Agent(self.agents, id)

    def with_team(self, team: str) -> Self:
        """The same credential and address, acting in another team."""
        # The same session and connections: a renewed token reaches both clients, and closing this one keeps them.
        return self._from_config(replace(self.config, team=team), self._t.http)

    def close(self) -> None:
        self._t.close()

    def __enter__(self) -> OpsAI:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class AsyncOpsAI:
    """The asynchronous client, the same surface as `OpsAI` with every call awaited."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        access_token: str | None = None,
        session: Session | None = None,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        config = Config.explicit(
            api_key=api_key,
            access_token=access_token,
            session=session,
            base_url=base_url,
            team=team,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
        )
        self._setup(config, http)

    def _setup(self, config: Config, http: httpx.AsyncClient | None) -> None:
        self.config = config
        self._t = AsyncTransport(self.config, http)
        self.raw = AsyncRaw(self._t)
        self.teams, self.cases = (AsyncResource(self.raw, NOUNS[n]) for n in ("teams", "cases"))
        self.threads = AsyncThreads(self.raw, NOUNS["threads"])
        self.skills = AsyncSkills(self.raw, NOUNS["skills"])
        self.guardrails, self.widgets, self.case_types, self.task_types = (
            AsyncResource(self.raw, NOUNS[n]) for n in ("guardrails", "widgets", "case_types", "task_types")
        )
        self.knowledge = AsyncKnowledge(self.raw, NOUNS["knowledge"])
        self.files = AsyncFiles(self.raw, NOUNS["files"])
        self.runs = AsyncRuns(self.raw, NOUNS["runs"])
        self.jobs = AsyncJobs(self.raw)
        self.tasks = AsyncTasks(self.raw, NOUNS["tasks"])
        self.agents = AsyncAgents(self.raw)
        self.workflows = AsyncWorkflows(self.raw, self.runs)
        self.apps = AsyncApps(self.raw)
        self.credentials = AsyncCredentials(self.raw, self.apps)
        self.accounts = AsyncAccounts(self.raw, self.apps)
        self.tools = AsyncTools(self.raw, self.apps, AsyncResource(self.raw, NOUNS["tools"]))
        self.secrets = AsyncSecrets(self.raw)
        self.egress = AsyncEgress(self.raw)
        self.policies = AsyncPolicies(self.raw)
        self.resources = AsyncResources(self.raw)
        self.templates = AsyncTemplates(self.raw)
        self.usage = AsyncUsage(self.raw)
        self.me = AsyncMe(self.raw)
        self.chat = AsyncChat(self.raw)
        self.models = AsyncModels(self.raw)

    @classmethod
    def _from_config(cls, config: Config, http: httpx.AsyncClient | None = None) -> Self:
        client = cls.__new__(cls)
        client._setup(config, http)
        return client

    @classmethod
    def from_login(
        cls,
        profile: str | None = None,
        *,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> Self:
        """As `OpsAI.from_login`."""
        config = login_config(
            profile, base_url=base_url, team=team, services=services, timeout=timeout, max_retries=max_retries
        )
        return cls._from_config(config, http)

    @classmethod
    def anonymous(
        cls,
        base_url: str,
        *,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> Self:
        """As `OpsAI.anonymous`."""
        config = Config.public(base_url, services=services, timeout=timeout, max_retries=max_retries)
        return cls._from_config(config, http)

    @classmethod
    async def sign_in(
        cls,
        email: str,
        password: str,
        *,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> Self:
        """As `OpsAI.sign_in`."""
        public = cls.anonymous(base_url or "", services=services, timeout=timeout, max_retries=max_retries, http=http)
        try:
            answer = await public.raw.platform.auth_sign_in({"email": email, "password": password})
        finally:
            await public.close()
        tokens = Session(answer["token"], answer["refreshToken"])
        config = Config.explicit(
            access_token=answer["token"],
            session=tokens,
            base_url=base_url,
            team=team,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
        )
        return cls._from_config(config, http)

    async def upload(
        self, name: str, content: bytes, *, mime: str, purpose: str, idempotency_key: str | None = None
    ) -> Any:
        return await self.files.upload(
            name, content, mime=mime, purpose=purpose, transport=self._t, idempotency_key=idempotency_key
        )

    def agent(self, id: str) -> AsyncAgent:
        """As `OpsAI.agent`: `await agent("question")` keeps the conversation on one thread."""
        return AsyncAgent(self.agents, id)

    def with_team(self, team: str) -> Self:
        # The same session and connections: a renewed token reaches both clients, and closing this one keeps them.
        return self._from_config(replace(self.config, team=team), self._t.http)

    async def close(self) -> None:
        await self._t.close()

    async def __aenter__(self) -> AsyncOpsAI:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()
