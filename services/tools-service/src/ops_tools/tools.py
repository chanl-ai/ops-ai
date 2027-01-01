"""The tools behind the gateway. Until real tool servers exist these are the Runtime's local demo tools, now
run here after the gateway has allowed the call instead of inside the Runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

import httpx

from ops_agent_kernel.ports import ToolOutcome
from ops_agents.activities.catalog import Catalog
from ops_agents.activities.tools import LocalToolExecutor
from ops_email import MailNotConfiguredError, MailSender, OutboundMessage, send_failure
from ops_identity import (
    ActingForPerson,
    Principal,
    ServiceCallError,
    ServiceClient,
    ServiceUnreachable,
    principal_of,
    segment,
)
from ops_service_kit.errors import ApiError
from ops_service_kit.http import Json, JsonValue

from .document_tools import CallOrigin
from .egress import EgressDenied
from .file_tools import FileTools
from .knowledge_tools import KnowledgeGrant, KnowledgeSearch
from .modules.review_events import APPLY_ACCESS, APPLY_RISK_REVIEW
from .modules.seed import DOCUMENT_TOOL_NAMES, FILE_TOOL_NAMES, KNOWLEDGE_TOOL_NAMES, WORKSPACE_TOOL_NAMES

if TYPE_CHECKING:
    from .mcp_tools import PlatformTools
    from .modules.service import ApprovalView

# The local executor refuses a write without a token. By the time a call reaches it the gateway has decided, so
# this marker only says so; the token itself was checked by OPA.
DECIDED = "gateway-allowed"
# The 4xx answers that say AI Risk did not look at the decision (timed out, busy), retried like a 5xx.
RISK_RETRY_STATUSES = frozenset({408, 429})
# The waits before each retry of an AI Risk that did not answer (5xx, 408, 429 or no answer). The retry is here, not the
# workflow's: a step retry of a reviewed write would need a second approval token, and the decision route answers the
# same decision on the same review id once. Three calls of at most 5 s and these waits fit the tool's 20 s limit.
RISK_RETRY_WAITS_S = (0.5, 2.0)
# The code of an AI Risk decision AI Risk never answered on any try: not recorded, so it may be applied again. The
# risk_review workflow opens the review again on it.
NOT_RECORDED = "not_recorded"
# What the reopened review tells the reviewer.
RETRY_NOTE = "Couldn't record the decision in AI Risk because it did not answer. Decide again to try once more."


@dataclass(frozen=True)
class ToolCaller:
    """Who a tool runs for: the verified caller the gateway decided for, the one way identity reaches tool code. Its
    tenant picks the modules, secrets and egress allow-list; its team is the team the call acts in."""

    tenant_id: str
    team_id: str | None
    sub: str
    kind: str
    # The people the call's approval token names, after the gateway verified it; empty for a call with none.
    approvers: tuple[str, ...] = ()
    # The person the call acts for, from a verified acting-for token; None for a call with nobody behind it.
    acting_for: ActingForPerson | None = None
    # A service caller's signed scopes (empty for a person): a knowledge source's sync holds knowledge:run.
    scopes: tuple[str, ...] = ()
    # The knowledge bases this call may search; None is not narrowed (a person's own call).
    grant: KnowledgeGrant | None = None
    # Whose rights a file read is checked with when it is not `acting_for`: the person or key that calls directly, or
    # the person a code run was started for.
    reader: Principal | None = None
    # The chat thread and turn and the run the call belongs to, from its run context.
    thread: str | None = None
    turn: str | None = None
    run: str | None = None
    # The agent acting, the message its reply answers and which of its document starts in that reply this is.
    act: str | None = None
    message: str | None = None
    nth: int | None = None
    only: Json | None = None

    def reads_as(self) -> Principal | None:
        """Whose rights a knowledge file is opened with. None only for a service acting for nobody (a schedule), which
        reads as its team; a person or key whose rights are not known here holds none."""
        if self.reader is not None:
            return self.reader
        if self.acting_for is not None:
            return principal_of(self.acting_for, self.tenant_id)
        if self.kind == "service":
            return None
        unknown = ActingForPerson(sub=self.sub, email="", name=self.sub, team_id=self.team_id or "")
        return principal_of(unknown, self.tenant_id)

    @classmethod
    def of(
        cls,
        p: Any,
        *,
        approvers: tuple[str, ...] = (),
        acting_for: ActingForPerson | None = None,
        grant: KnowledgeGrant | None = None,
        reader: Principal | None = None,
        run_context: Json | None = None,
    ) -> ToolCaller:
        """From an ops_identity Principal; a tenant is required, never defaulted. A service that names no grant is
        given none, so a caller that forgets to say what it was given searches nothing."""
        if not p.tenant_id:
            raise ValueError("A tool call names no tenant.")
        if reader is None and isinstance(p, Principal) and p.kind != "service":
            # Their own verified rights, which the `acting_for` a console run names them with does not carry.
            reader = p
        at = run_context or {}
        return cls(
            tenant_id=str(p.tenant_id),
            team_id=p.team_id,
            sub=str(p.sub),
            kind=str(p.kind),
            approvers=approvers,
            acting_for=acting_for,
            scopes=tuple(str(x) for x in (getattr(p, "scopes", None) or ())) if str(p.kind) == "service" else (),
            grant=grant if grant is not None or str(p.kind) != "service" else KnowledgeGrant(),
            reader=reader,
            thread=cast("str | None", at.get("thread")),
            turn=cast("str | None", at.get("turn")),
            run=cast("str | None", at.get("run")),
            act=cast("str | None", at.get("act")),
            message=cast("str | None", at.get("message")),
            nth=cast("int | None", at.get("nth")),
            only=cast("Json | None", at.get("only")),
        )


class AccessDecisions(Protocol):
    async def apply_access_decision(
        self,
        tenant_id: str,
        module_id: str,
        *,
        approval_id: str,
        decision: str,
        reason: str | None,
        by: str | None,
        team_id: str | None = None,
        deciders: Sequence[str] = (),
        acting_for: Principal | None = None,
    ) -> ApprovalView | Mapping[str, JsonValue]: ...


class ToolRunner(Protocol):
    async def run(
        self, tool: str, arguments: Mapping[str, JsonValue], *, key: str, caller: ToolCaller
    ) -> ToolOutcome: ...


class LocalToolRunner:
    def __init__(
        self,
        catalog: Catalog,
        mail: MailSender | None = None,
        *,
        mailbox_sender: Callable[[str, str, str], Awaitable[MailSender]] | None = None,
        cases: ServiceClient | None = None,
        decisions: AccessDecisions | None = None,
        file_tools: FileTools | None = None,
        knowledge: KnowledgeSearch | None = None,
        workspace: PlatformTools | None = None,
        platform: ServiceClient | None = None,
    ) -> None:
        """`mail` is the install's own sender (ops_email.EmailProviders), for a send_reply that names no mailbox;
        without one, or with none configured, such a send fails with that reason. `mailbox_sender(tenant, team,
        address)` is the sender of a named mailbox of the caller's team (mailboxes.MailboxSenders), used when
        send_reply names `mailbox`. `cases` is agents-service, where open_case opens a case in the caller's team.
        `file_tools` reads the caller's team's files and documents through documents-service, a knowledge base's file
        only when whoever is behind the call may read knowledge, and makes, reads and edits documents as the person
        asking; `knowledge` searches its knowledge bases through kb-service. `workspace` runs the Workspace app's
        tools (mcp_tools.WORKSPACE) as the person the call acts for. `platform` is platform-service, as this service
        with `risk:manage`, where apply_risk_review hands an AI Risk review's decision back."""
        self.tools = LocalToolExecutor(catalog)
        self.mail = mail
        self.mailbox_sender = mailbox_sender
        self.cases = cases
        self.decisions = decisions
        self.file_tools = file_tools
        self.knowledge = knowledge
        self.workspace = workspace
        self.platform = platform

    async def run(self, tool: str, arguments: Mapping[str, JsonValue], *, key: str, caller: ToolCaller) -> ToolOutcome:
        # send_acknowledgement sends the same way; it is declared a write that runs at once (seed.SENDS).
        if tool in ("send_reply", "send_acknowledgement"):
            message = OutboundMessage(
                key, (cast(str, arguments["to"]),), cast(str, arguments["subject"]), cast(str, arguments["body"])
            )
            mailbox = str(arguments.get("mailbox") or "")
            try:
                sender = await self._mailbox_sender(caller, mailbox) if mailbox else self._process_sender(caller)
                reference = await sender.send(message)
            except MailNotConfiguredError as e:
                return ToolOutcome(False, {"status": "failed", "error": str(e)})
            except EgressDenied as e:
                error: Json = {"code": "EGRESS_DENIED", "message": str(e), "side": "ours"}
                return ToolOutcome(False, {"status": "failed", "error": error})
            except (OSError, httpx.HTTPError) as e:
                return ToolOutcome(False, {"status": "failed", "error": send_failure(e)})
            return ToolOutcome(True, {"status": "sent", "reference": reference})
        if tool == "open_case":
            return await self._open_case(arguments, key, caller)
        if tool in (*FILE_TOOL_NAMES, *DOCUMENT_TOOL_NAMES):
            if self.file_tools is None:
                return ToolOutcome(False, {"error": "This tools-service reads no files: documents-service is not set."})
            return await self.file_tools.run(
                tool,
                cast(Json, arguments),
                tenant=caller.tenant_id,
                team=caller.team_id,
                person=caller.reads_as(),
                origin=CallOrigin(
                    key,
                    caller.thread,
                    caller.turn,
                    caller.run,
                    act=caller.act,
                    message=caller.message,
                    nth=caller.nth,
                    only=caller.only,
                ),
            )
        if tool in KNOWLEDGE_TOOL_NAMES:
            if self.knowledge is None:
                return ToolOutcome(False, {"error": "This tools-service searches no knowledge: kb-service is not set."})
            return await self.knowledge.run(
                cast(Json, arguments), tenant=caller.tenant_id, team=caller.team_id, grant=caller.grant
            )
        if tool in WORKSPACE_TOOL_NAMES:
            return await self._workspace(tool, arguments, caller)
        if tool == APPLY_ACCESS:
            return await self._apply_access(arguments, caller)
        if tool == APPLY_RISK_REVIEW:
            return await self._apply_risk_review(arguments, caller)
        return await self.tools.execute(tool, cast(Json, arguments), key=key, approval_token=DECIDED)

    async def _workspace(self, tool: str, arguments: Mapping[str, JsonValue], caller: ToolCaller) -> ToolOutcome:
        """A Workspace tool, run as the person the call acts for with only the cells their acting-for token says they
        hold in the call's team; the owning service decides again with its own check. Never on the calling service's
        own rights: a call that names no person, or a person of another team, is refused."""
        person = caller.acting_for
        if self.workspace is None:
            return ToolOutcome(False, {"error": "This tools-service runs no Workspace tools."})
        if person is None or not caller.team_id or person.team_id != caller.team_id:
            return ToolOutcome(
                False,
                {"error": {"code": "acting_for_required", "status": 403, "message": "A Workspace tool acts only "
                "for the person asking, in their own team."}},
            )  # fmt: skip
        who = principal_of(person, caller.tenant_id)
        return await self.workspace.run(tool, dict(arguments), who=who, team=caller.team_id)

    async def _apply_access(self, arguments: Mapping[str, JsonValue], caller: ToolCaller) -> ToolOutcome:
        """A tool access request's decision, applied to the module's grant. Who decided is the person the
        verified approval token names; the request must be one the calling team decides."""
        if self.decisions is None:
            return ToolOutcome(False, {"error": "This tools-service applies no access decisions."})
        if not caller.approvers:
            return ToolOutcome(False, {"error": "An access decision needs the approval of the person who made it."})
        try:
            approval = await self.decisions.apply_access_decision(
                caller.tenant_id,
                str(arguments["moduleId"]),
                approval_id=str(arguments["approvalId"]),
                decision=str(arguments["decision"]),
                reason=cast(str | None, arguments.get("reason")),
                by=caller.approvers[0],
                team_id=caller.team_id,
                deciders=caller.approvers,
                acting_for=principal_of(caller.acting_for, caller.tenant_id) if caller.acting_for else None,
            )
        except ApiError as e:
            return ToolOutcome(False, {"error": str(e), "code": e.code})
        return ToolOutcome(True, {"approvalId": approval["id"], "status": approval["status"]})

    async def _apply_risk_review(self, arguments: Mapping[str, JsonValue], caller: ToolCaller) -> ToolOutcome:
        """An AI Risk review's decision, handed to platform-service's decision route in the call's team. Who decided
        is the person the verified approval token names. AI Risk's refusal is the answer, sent once; an AI Risk that
        did not answer is called again after each of RISK_RETRY_WAITS_S, then the call fails with NOT_RECORDED."""
        if self.platform is None:
            return ToolOutcome(False, {"error": "This tools-service hands no AI Risk decisions back: platform-service "
            "is not set."})  # fmt: skip
        if not caller.approvers:
            return ToolOutcome(False, {"error": "An AI Risk decision needs the approval of the person who made it."})
        if not caller.team_id:
            return ToolOutcome(False, {"error": "An AI Risk decision acts in a team; this call acts in none."})
        body: dict[str, JsonValue] = {
            "projectId": arguments["projectId"],
            "assessmentId": arguments["assessmentId"],
            "decision": arguments["decision"],
            "decider": caller.approvers[0],
        }
        if arguments.get("reason"):
            body["reason"] = arguments["reason"]
        try:
            path = f"/v1/risk/reviews/{segment(str(arguments['reviewId']))}/decision"
        except ValueError:
            return ToolOutcome(False, {"error": "The review id is not one id.", "code": "validation_failed"})
        for wait in (*RISK_RETRY_WAITS_S, None):
            try:
                answer = await self.platform.post(path, body, tenant=caller.tenant_id, team=caller.team_id)
            except ServiceCallError as e:
                if e.status < 500 and e.status not in RISK_RETRY_STATUSES:
                    return ToolOutcome(False, {"error": str(e), "code": e.code, "status": e.status})
                if wait is None:
                    return ToolOutcome(False, {"error": str(e), "code": NOT_RECORDED, "message": RETRY_NOTE})
            except ServiceUnreachable as e:
                if wait is None:
                    return ToolOutcome(False, {"error": str(e), "code": NOT_RECORDED, "message": RETRY_NOTE})
            else:
                return ToolOutcome(True, cast(Json, answer))
            await asyncio.sleep(wait)
        raise AssertionError("unreachable: the last attempt returns")

    async def _open_case(self, arguments: Mapping[str, JsonValue], key: str, caller: ToolCaller) -> ToolOutcome:
        """A case in the caller's team, keyed by the call so a retried call finds the case it opened."""
        if self.cases is None:
            return ToolOutcome(False, {"error": "This tools-service opens no cases: agents-service is not configured."})
        if not caller.team_id:
            return ToolOutcome(False, {"error": "A case belongs to a team; this call acts in none."})
        body = {
            "subject": arguments["subject"],
            "priority": arguments.get("priority") or "normal",
            "customerId": arguments.get("customerId"),
            "customerName": arguments.get("customerName"),
            "producerKey": f"tool:{key}",
        }
        try:
            case = await self.cases.post("/v1/cases", body, tenant=caller.tenant_id, team=caller.team_id)
        except ServiceCallError as e:
            return ToolOutcome(False, {"error": str(e), "code": e.code})
        except ServiceUnreachable:
            return ToolOutcome(False, {"error": "Cases cannot be reached; try again shortly."})
        return ToolOutcome(True, {"caseId": case["id"], "status": case["status"]})

    def _process_sender(self, caller: ToolCaller) -> MailSender:
        sender = self.mail
        if sender is None:
            raise MailNotConfiguredError("No mail provider is configured for send_reply.")
        return sender

    async def _mailbox_sender(self, caller: ToolCaller, mailbox: str) -> MailSender:
        """A reply from a named mailbox goes out only through a mailbox of the team the call acts in."""
        if not caller.team_id:
            raise MailNotConfiguredError(
                f"A reply from {mailbox} needs a call that acts in a team; this one names none."
            )
        if self.mailbox_sender is None:
            raise MailNotConfiguredError(f"This tools-service sends from no mailbox, so {mailbox} cannot reply.")
        return await self.mailbox_sender(caller.tenant_id, caller.team_id, mailbox)
