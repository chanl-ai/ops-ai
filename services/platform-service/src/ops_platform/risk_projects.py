"""Creating and deleting a saved AI Risk project. A create runs every platform check, then makes its knowledge base
in kb-service as the person, then its row; a delete (`ProjectDelete`) drops the base first, then the row.

The base and the row live in two services' databases with no transaction across them, so the order decides what a
failure leaves. Nothing is asked of kb-service until every platform check has passed (sign-in, area, cell, body,
source, name and subject free, subject in the team). The base id is derived from the project id (`kb_<project id>`),
and the client may send the project id, so a repeat of the same create finds what the first one made:

| Case | Left | Answer |
|---|---|---|
| kb-service refuses | nothing | its status, worded for the project |
| kb-service does not answer (it may have acted) | nothing, once the one delete lands | 503 knowledge_unavailable |
| the row is refused after the base was made | nothing, once the one delete lands | 409 |
| the request is cancelled (client gone, server stopping) | nothing, once the shielded delete lands | none |
| the process stops between base and row, or a delete fails | the base, logged with its id | a repeat repairs it |
| the same create after it succeeded | the first project | 200 with it |
| two creates of one id overlap | the saved project and its base | 200 with it, or 409 for another body |

Before any delete the row at the project id is read again: a row there owns the base, so nothing is deleted.

No other service is called while a platform transaction is open: each store call is its own short transaction.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, ValidationError

from ops_identity.client import ServiceCallError, ServiceUnreachable
from ops_service_kit.errors import Conflict, Forbidden, NotFound, ServiceUnavailable, ValidationFailed
from ops_service_kit.http import In, Json, Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.logging import get_logger
from ops_service_kit.names import Name120

from .as_person import NewBase, Person, PersonCalls
from .risk import Level, ProjectKind, ProjectStatus
from .risk_lines import BusinessLines, team_lines
from .store.members import Actor
from .store.policies import PolicyStore
from .store.risk_projects import InventoryRow, ProjectConflict, RiskProjectRecord, RiskProjects
from .teams import Members

log = get_logger(__name__)

SubjectKind = Literal["agent", "workflow"]


class SubjectIn(In):
    kind: SubjectKind
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class RiskProjectIn(In):
    # The console makes one per dialog so a repeated create finds its first result; kb-service takes the base id
    # `kb_<id>`, so it is lower case.
    id: str | None = Field(default=None, pattern=r"^rp_[a-z0-9_]{1,40}$")
    name: Name120
    # None: Other.
    kind: ProjectKind | None = None
    # Only for kind agent or workflow, and of that kind: the team's agent or workflow the project stands for.
    subject: SubjectIn | None = None
    business_line: str | None = Field(default=None, min_length=1, max_length=80)
    uses_ai: bool
    # None: not rated until the project is assessed. Critical only comes from an assessment or from a team admin's
    # level set with a reason (PUT .../risk-level), so a create cannot start there.
    residual: Literal["high", "medium", "low"] | None = None
    # The AI inventory's fields for the system the project stands for: who makes it (GET /v1/risk/provider-options
    # offers the team's; any other is added by naming it), which of their models or products, and the version in use.
    provider: str | None = Field(default=None, min_length=1, max_length=80)
    model: str | None = Field(default=None, min_length=1, max_length=120)
    version: str | None = Field(default=None, min_length=1, max_length=40)
    owner_user_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            "Who answers for the project: a user id from GET /v1/risk/owner-options, an active member of the acting "
            "team. It gives them no access. Left out, the caller owns it."
        ),
    )

    def owner(self, actor: Actor) -> str:
        return self.owner_user_id or actor.user_id


class RiskSubjectRef(Out):
    kind: SubjectKind
    id: str


class RiskProject(Out):
    id: str
    name: str
    kind: ProjectKind | None
    subject: RiskSubjectRef | None
    business_line: str | None
    owner_user_id: str
    uses_ai: bool
    status: ProjectStatus
    residual: Level | None
    kb_id: str
    revision: int
    created_at: str
    provider: str | None = None
    model: str | None = None
    version: str | None = None


def project_out(p: RiskProjectRecord) -> RiskProject:
    return RiskProject(
        id=p.id,
        name=p.name,
        kind=p.kind,  # pyright: ignore[reportArgumentType]
        subject=RiskSubjectRef(kind=p.subject_kind, id=p.subject_id)  # pyright: ignore[reportArgumentType]
        if p.subject_kind and p.subject_id
        else None,
        business_line=p.business_line,
        owner_user_id=p.owner_user_id,
        uses_ai=p.uses_ai,
        status=p.status,  # pyright: ignore[reportArgumentType]
        residual=p.residual,  # pyright: ignore[reportArgumentType]
        kb_id=p.kb_id,
        revision=p.revision,
        created_at=p.created_at,
        provider=p.provider,
        model=p.model,
        version=p.version,
    )


InventorySource = Literal["built_here", "added"]


class InventoryEntry(Out):
    """A risk project as the AI inventory lists it: the system, who answers for it and its risk level. `source` is
    `built_here` for a project standing for an agent or workflow of this install, else `added`; `riskLevel` is None
    until the project is rated."""

    id: str
    name: str
    kind: ProjectKind | None
    source: InventorySource
    owner_user_id: str
    # None once the owner is no longer in the workspace.
    owner: str | None
    business_line: str | None
    provider: str | None
    model: str | None
    version: str | None
    risk_level: Level | None
    subject: RiskSubjectRef | None
    created_at: str


def entry_out(row: InventoryRow) -> InventoryEntry:
    kind, sid = row.subject_kind, row.subject_id
    return InventoryEntry.model_validate(
        {
            **row.model_dump(exclude={"subject_kind", "subject_id"}),
            "risk_level": None if row.risk_level == "not_rated" else row.risk_level,
            "subject": RiskSubjectRef.model_validate({"kind": kind, "id": sid}) if kind and sid else None,
        }
    )


def _line_key(line: str | None) -> str | None:
    """A business line as compared: spaces tidied and case folded, as the team's own spelling is saved for it."""
    return " ".join(line.split()).casefold() if line is not None else None


def _same(p: RiskProjectRecord, body: RiskProjectIn, owner: str) -> bool:
    subject = (body.subject.kind, body.subject.id) if body.subject else (None, None)
    saved = (p.name, p.kind, (p.subject_kind, p.subject_id), _line_key(p.business_line), p.uses_ai, p.residual)
    asked = (body.name, body.kind, subject, _line_key(body.business_line), body.uses_ai, body.residual)
    system = (p.provider, p.model, p.version)
    return (saved, p.owner_user_id, system) == (asked, owner, (body.provider, body.model, body.version))


UNREACHABLE = "The project was not created because Knowledge could not be reached. Try again in a minute."
ID_TAKEN = "The project was not created because its id is in use. Press Create again."


@dataclass
class ProjectDelete:
    store: RiskProjects
    people: Members
    stored: bool

    async def delete(self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], project_id: str) -> None:
        """Deletes the project's knowledge base as the person, then the project with its audit entry. A team admin
        (`team.manage`) only. The base goes first: when Knowledge does not answer the project stays, and the same
        delete again finishes it; a base already gone is no reason to keep the project."""
        if not self.stored:
            raise Conflict(
                "Projects are not saved while AI Risk shows sample data, so none can be deleted.", code="sample_source"
            )
        await self.people.require_admin(actor, "team", "manage", in_team=True)
        held = await self.store.one(actor.tenant_id, actor.team_id, project_id)
        if held is None:
            raise NotFound("No risk project with that id in this team.")
        try:
            await calls_of().drop_base(person, held.kb_id)
        except ServiceUnreachable:
            raise ServiceUnavailable(
                "The project was not deleted because Knowledge could not be reached. Try again in a minute.",
                code="knowledge_unavailable",
            ) from None
        except ServiceCallError as e:
            if e.status != 404:
                raise
        await self.store.delete(
            actor.tenant_id, actor.team_id, project_id, actor=actor.user_id, request_id=actor.request_id
        )


@dataclass
class ProjectCreate:
    store: RiskProjects
    policies: PolicyStore
    lines: BusinessLines
    people: Members
    stored: bool

    async def create(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], body: RiskProjectIn
    ) -> tuple[int, RiskProject]:
        """The project and 201, or 200 with the project a repeat of the same create already saved."""
        if not self.stored:
            raise Conflict(
                "Projects are not saved while AI Risk shows sample data. Ask whoever runs your install to switch it "
                "to saved data.",
                code="sample_source",
            )
        # Built here, not by the route: an install on sample data has no kb or agents endpoint to build it from.
        calls = calls_of()
        project_id = body.id or new_id("rp")
        # A repeat of a saved create answers with the project before the body is checked again: a business line
        # removed since the first reply was lost must not turn it into a refusal.
        if (held := await self._held(actor, body, project_id)) is not None:
            return held
        line, new_line = await self._check_body(actor, body)
        subject = (body.subject.kind, body.subject.id) if body.subject else None
        await self._names_free(actor, person, calls, body.name, body.subject)
        if new_line:
            # Added before anything is made, so a refusal (the team's limit, or the lines changing under it) leaves no
            # project behind it. A create that fails later keeps the line: it is one the team admin chose.
            await self.lines.add(actor, new_line)
        kb_id = f"kb_{project_id}"
        try:
            await self._make_base(person, calls, kb_id, body.name, owner=body.owner(actor))
        except ServiceUnavailable:
            # It may have made the base before the connection broke: one delete, unless a create of this id saved
            # its row meanwhile and so owns the base.
            if (held := await self._held(actor, body, project_id)) is not None:
                return held
            await self._drop(actor, person, calls, kb_id, project_id)
            raise
        except asyncio.CancelledError:
            # Cancelled while Knowledge was making the base, which it may have finished.
            await asyncio.shield(self._drop(actor, person, calls, kb_id, project_id))
            raise
        now = now_iso()
        record = RiskProjectRecord(
            id=project_id,
            team_id=actor.team_id,
            name=body.name,
            kind=body.kind,
            subject_kind=subject[0] if subject else None,
            subject_id=subject[1] if subject else None,
            business_line=line,
            owner_user_id=body.owner(actor),
            uses_ai=body.uses_ai,
            status="scoping",
            residual=body.residual,
            kb_id=kb_id,
            revision=0,
            created_by=actor.user_id,
            created_at=now,
            updated_at=now,
            provider=body.provider,
            model=body.model,
            version=body.version,
        )
        try:
            await self.store.insert(actor.tenant_id, record, actor=actor.user_id, request_id=actor.request_id)
        except ProjectConflict as e:
            # A create of this id that saved first adopted the same base, so it answers for this one too.
            if (held := await self._held(actor, body, project_id)) is not None:
                return held
            await self._drop(actor, person, calls, kb_id, project_id)
            if e.held == "id":
                # Another team's project holds the id (the key is workspace-wide): the dialog makes a new one.
                raise Conflict(ID_TAKEN, code="id_taken") from None
            # The project that won the race now holds the name or subject, so the check names which one.
            await self._names_free(actor, person, calls, body.name, body.subject)
            raise Conflict(
                "Another risk project with this name was just saved in this team.",
                code="name_taken",
                details={"field": "name"},
            ) from None
        except BaseException:
            # Cancellation too: a client that goes away, or a server that stops the request, must not leave the base.
            # Shielded, so the delete finishes even though the request itself was cancelled.
            await asyncio.shield(self._drop(actor, person, calls, kb_id, project_id))
            raise
        return 201, project_out(record)

    async def _held(self, actor: Actor, body: RiskProjectIn, project_id: str) -> tuple[int, RiskProject] | None:
        """200 with the project saved at the id for the same body, 409 for a different one, None when none is saved."""
        held = await self.store.one(actor.tenant_id, actor.team_id, project_id)
        if held is None:
            return None
        if _same(held, body, body.owner(actor)):
            return 200, project_out(held)
        # The first create saved and its reply was lost, then the form changed: the project exists as first sent.
        raise Conflict(
            f"{held.name} was already created. Open it to see what was saved.",
            code="already_created",
            details={"projectId": project_id},
        )

    async def _check_body(self, actor: Actor, body: RiskProjectIn) -> tuple[str | None, str | None]:
        """The line to save (the team's own spelling when it has the line in any case) and, when the team does not
        have it, the line to add before the base is made. A new line needs `team.manage`, as adding it elsewhere
        does; it is checked here, before Knowledge makes the base."""
        wants = body.kind if body.kind in ("agent", "workflow") else None
        if wants != (body.subject.kind if body.subject else None):
            raise ValidationFailed(
                "subject: name the agent or workflow for a project of that kind, and only for one.",
                details={"field": "subject"},
            )
        # Checked before a line is added or a base made, so a refused owner leaves nothing behind. Only a picked owner
        # is checked: with none picked the creator owns it. This is team membership, not access; the owner gets none.
        picked = body.owner_user_id
        if picked is not None and not await self.people.is_active_member(actor, picked):
            raise ValidationFailed(
                "ownerUserId: choose someone in this team as the owner.", details={"field": "ownerUserId"}
            )
        if body.business_line is None:
            return None, None
        asked = " ".join(body.business_line.split())
        lines = team_lines(await self.policies.values(actor.tenant_id), actor.team_id)
        known = next((line for line in lines if line.casefold() == asked.casefold()), None)
        if known is not None:
            return known, None
        try:
            await self.people.require_admin(actor, "team", "manage", in_team=True)
        except Forbidden:
            raise ValidationFailed(
                "businessLine: choose one of this team's business lines. Only a team admin adds a new one.",
                details={"field": "businessLine"},
            ) from None
        return asked, asked

    async def _names_free(
        self, actor: Actor, person: Person, calls: PersonCalls, name: str, subject: SubjectIn | None
    ) -> None:
        """The name and subject are free in the team, and the subject is the team's; nothing is asked of kb-service."""
        held = (subject.kind, subject.id) if subject else None
        taken = await self.store.taken(actor.tenant_id, actor.team_id, name, held)
        if taken.name is not None:
            raise Conflict(
                f"This team already has a risk project named {taken.name}.",
                code="name_taken",
                details={"field": "name"},
            )
        if subject is None:
            return
        found = await self._subject_in_team(person, calls, subject)
        if taken.subject is not None:
            raise Conflict(
                f"{found.get('name') or subject.id} already has a risk project, {taken.subject}. Open that project "
                "instead.",
                code="subject_taken",
                details={"field": "subject", "projectId": taken.subject_project},
            )

    async def _subject_in_team(self, person: Person, calls: PersonCalls, subject: SubjectIn) -> Json:
        try:
            found = await calls.subject(person, subject.kind, subject.id)
        except ServiceUnreachable as e:
            raise ServiceUnavailable(
                "The project was not created because Agents could not be reached. Try again in a minute.",
                code="agents_unavailable",
            ) from e
        if found is None:
            raise ValidationFailed(
                "subject: that agent or workflow is not in this team. Pick one from this team's list.",
                details={"field": "subject"},
            )
        return found

    async def _make_base(self, person: Person, calls: PersonCalls, kb_id: str, name: str, *, owner: str) -> None:
        body: NewBase = {
            "id": kb_id,
            "name": f"Risk: {name}",
            "owner": owner,
            "description": f"Documents of the AI Risk project {name}.",
        }
        try:
            await calls.make_base(person, body)
        except ServiceUnreachable as e:
            raise ServiceUnavailable(UNREACHABLE, code="knowledge_unavailable") from e
        except ServiceCallError as e:
            if e.code == "id_retired":
                # The dialog answers this code with a new project id; nothing was made.
                e.message = "The project was not created because a deleted project used this id. Press Create again."
                raise
            if e.status == 409 and await self._own_base(person, calls, body):
                return  # a base an earlier attempt made before it stopped: the row is saved on it
            if e.code == "id_taken":
                # Held by a base this person cannot see (another team's): the dialog makes a new id; the name is free.
                e.message = ID_TAKEN
            elif e.status == 409:
                e.message = (
                    f"A knowledge base named Risk: {name} already exists in this team. Rename it or choose another "
                    "project name."
                )
            elif e.status == 403:
                e.message = (
                    "The project was not created because your role cannot add knowledge bases. Ask a team admin."
                )
            raise

    @staticmethod
    async def _own_base(person: Person, calls: PersonCalls, made: NewBase) -> bool:
        """Whether the base at the id is one this create made: kb-service shows the person only bases of the acting
        team (and workspace ones), and the name, description and owner this create writes must all match, so a base
        someone else made at a chosen id is never adopted."""
        try:
            found = await calls.read_base(person, made["id"])
        except (ServiceCallError, ServiceUnreachable, ValidationError):
            return False
        if found is None or found.protection is not None:
            return False
        return (found.name, found.description, found.owner) == (made["name"], made["description"], made["owner"])

    async def _drop(self, actor: Actor, person: Person, calls: PersonCalls, kb_id: str, project_id: str) -> None:
        """Deletes the base, unless a row at the project id now points at it."""
        try:
            held = await self.store.one(actor.tenant_id, actor.team_id, project_id)
        except Exception as e:
            # The database that refused the row may refuse this read too: keep the base, say so, and let the caller
            # raise its own error.
            log.warning("risk_project_base_left", kb_id=kb_id, project_id=project_id, error=str(e))
            return
        if held is not None:
            return
        try:
            await calls.drop_base(person, kb_id)
        except (ServiceCallError, ServiceUnreachable) as e:
            # Left in the team's Knowledge list; the same create with this project id saves the row on it.
            log.warning("risk_project_base_left", kb_id=kb_id, project_id=project_id, error=str(e))
