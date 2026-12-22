"""A risk project's register and its own edits: each risk's create, change and close, and a project's name and owner.

Scores and bands are worked out here from likelihood and impact (1 to 5 each), never taken from the client: a body
naming a score is refused as an unknown field. A change names the revision it was made from, and one made from an
older copy is refused with the words to reload. Nothing is written on an install that shows sample data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ops_service_kit.errors import Conflict, NotFound, ValidationFailed
from ops_service_kit.http import In, Out
from ops_service_kit.ids import now_iso

from .risk_projects import RiskProject, project_out
from .store.members import Actor
from .store.risk_entries import Column, EntryRecord, RiskEntries
from .store.risk_projects import ProjectConflict, RiskProjects
from .teams import Members

Band = Literal["high", "medium", "low"]
Origin = Literal["internal", "third_party"]
Score = Annotated[int, Field(ge=1, le=5)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
EntryId = Annotated[str, StringConstraints(pattern=r"^re_[A-Za-z0-9_-]{1,60}$")]
UserId = Annotated[str, StringConstraints(min_length=1, max_length=64)]

# The lowest score of each band on a 5 by 5 grid, highest first.
BANDS: tuple[tuple[int, Band], ...] = ((15, "high"), (5, "medium"), (1, "low"))

_NO_PROJECT = "No risk project with that id in this team."
_NO_RISK = "No risk with that id on this project."
STALE = "Someone changed this since you opened it. Reload to see their change, then make yours again."


def band(score: int) -> Band:
    return next(b for low, b in BANDS if score >= low)


def sample_refusal(what: str = "Risks") -> Conflict:
    return Conflict(
        f"{what} are not saved while AI Risk shows sample data. Ask whoever runs your install to switch it to saved "
        "data.",
        code="sample_source",
    )


class RiskEntryIn(In):
    id: EntryId = Field(description="The new risk's id (re_...), chosen by the client so a repeat is safe.")
    title: Text
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    origin: Origin
    likelihood: Score
    impact: Score
    residual_likelihood: Score | None = None
    residual_impact: Score | None = None
    cause: Long | None = None
    consequence: Long | None = None
    mitigation: Long | None = None
    due_on: date | None = None
    owner: UserId | None = Field(default=None, description="A user id from GET /v1/risk/owner-options.")


class RiskEntryPatch(In):
    revision: int = Field(description="The revision the change was made from.")
    title: Text | None = None
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    likelihood: Score | None = None
    impact: Score | None = None
    residual_likelihood: Score | None = None
    residual_impact: Score | None = None
    cause: Long | None = None
    consequence: Long | None = None
    mitigation: Long | None = None
    due_on: date | None = None
    owner: UserId | None = None


class RiskCloseIn(In):
    revision: int


class ProjectEditIn(In):
    revision: int
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    owner: UserId | None = Field(default=None, description="A user id from GET /v1/risk/owner-options.")


class RiskEntry(Out):
    id: str
    project_id: str
    title: str
    category: str
    origin: Origin
    likelihood: int
    impact: int
    residual_likelihood: int | None
    residual_impact: int | None
    inherent_score: int
    residual_score: int | None
    # From the residual score when rated, else the inherent one.
    band: Band
    status: Literal["open", "closed"]
    cause: str | None
    consequence: str | None
    mitigation: str | None
    due_on: str | None
    owner: str | None
    from_draft: bool
    revision: int
    created_by: str
    created_at: str
    updated_at: str
    closed_at: str | None


class RiskRegister(Out):
    """A project's whole register, newest first; a register is small enough to answer in one page."""

    data: list[RiskEntry]


def entry_out(e: EntryRecord) -> RiskEntry:
    return RiskEntry.model_validate(
        {
            **{k: v for k, v in e.__dict__.items() if k not in {"owner_user_id", "draft_item_id", "closed_by"}},
            "band": band(e.residual_score or e.inherent_score),
            "owner": e.owner_user_id,
            "from_draft": e.draft_item_id is not None,
        }
    )


def _scores(likelihood: int, impact: int, rl: int | None, ri: int | None) -> tuple[int, int | None]:
    if (rl is None) != (ri is None):
        raise ValidationFailed(
            "residualLikelihood: rate both residual likelihood and impact, or neither.",
            details={"field": "residualLikelihood"},
        )
    return likelihood * impact, rl * ri if rl is not None and ri is not None else None


def new_entry(actor: Actor, project_id: str, body: RiskEntryIn, *, draft_item_id: str | None = None) -> EntryRecord:
    inherent, residual = _scores(body.likelihood, body.impact, body.residual_likelihood, body.residual_impact)
    at = now_iso()
    return EntryRecord(
        id=body.id, project_id=project_id, title=body.title, category=body.category, likelihood=body.likelihood,
        impact=body.impact, residual_likelihood=body.residual_likelihood, residual_impact=body.residual_impact,
        inherent_score=inherent, residual_score=residual, owner_user_id=body.owner, mitigation=body.mitigation,
        due_on=body.due_on.isoformat() if body.due_on else None, status="open", cause=body.cause,
        consequence=body.consequence, origin=body.origin, draft_item_id=draft_item_id, revision=1,
        created_by=actor.user_id, created_at=at, updated_at=at,
    )  # fmt: skip


@dataclass
class Register:
    entries: RiskEntries
    projects: RiskProjects
    people: Members
    stored: bool

    async def list(self, actor: Actor, project_id: str) -> RiskRegister:
        found = await self.entries.of_project(actor.tenant_id, actor.team_id, project_id)
        if found is None:
            raise NotFound(_NO_PROJECT)
        return RiskRegister(data=[entry_out(e) for e in found])

    async def _owner(self, actor: Actor, owner: str | None) -> None:
        if owner is not None and not await self.people.is_active_member(actor, owner):
            raise ValidationFailed(
                "owner: choose a member of this team as the owner.", code="owner_not_member", details={"field": "owner"}
            )

    async def create(self, actor: Actor, project_id: str, body: RiskEntryIn) -> tuple[int, RiskEntry]:
        """201 with the saved risk, or 200 with it for the same create again."""
        if not self.stored:
            raise sample_refusal()
        await self._owner(actor, body.owner)
        made = new_entry(actor, project_id, body)
        outcome, saved = await self.entries.create(
            actor.tenant_id, actor.team_id, made, actor=actor.user_id, request_id=actor.request_id
        )
        if outcome == "no_project" or saved is None:
            raise NotFound(_NO_PROJECT)
        if outcome == "changed":
            raise Conflict(
                "A risk with this id was saved with other values. Reload the register to see it.",
                code="already_created",
                details={"riskId": saved.id},
            )
        return (201 if outcome == "created" else 200), entry_out(saved)

    async def change(self, actor: Actor, project_id: str, risk_id: str, body: RiskEntryPatch) -> RiskEntry:
        if not self.stored:
            raise sample_refusal()
        sent = body.model_dump(exclude={"revision"}, exclude_unset=True)
        await self._owner(actor, sent.get("owner"))
        values: dict[str, Column] = {
            ("owner_user_id" if k == "owner" else k): (v.isoformat() if isinstance(v, date) else v)
            for k, v in sent.items()
        }
        held = await self.entries.of_project(actor.tenant_id, actor.team_id, project_id)
        current = next((e for e in held or [] if e.id == risk_id), None)
        if current is None:
            raise NotFound(_NO_RISK)
        if {"likelihood", "impact", "residual_likelihood", "residual_impact"} & values.keys():
            sent_now = body.model_fields_set
            inherent, residual = _scores(
                body.likelihood if body.likelihood is not None else current.likelihood,
                body.impact if body.impact is not None else current.impact,
                body.residual_likelihood if "residual_likelihood" in sent_now else current.residual_likelihood,
                body.residual_impact if "residual_impact" in sent_now else current.residual_impact,
            )
            values |= {"inherent_score": inherent, "residual_score": residual}
        return await self._write(actor, project_id, risk_id, revision=body.revision, values=values)

    async def close(self, actor: Actor, project_id: str, risk_id: str, body: RiskCloseIn) -> RiskEntry:
        if not self.stored:
            raise sample_refusal()
        values: dict[str, Column] = {"status": "closed", "closed_at": now_iso(), "closed_by": actor.user_id}
        return await self._write(
            actor, project_id, risk_id, revision=body.revision, values=values, action="risk_entry.close"
        )

    async def _write(
        self, actor: Actor, project_id: str, risk_id: str, *, revision: int, values: dict[str, Column],
        action: str = "risk_entry.update",
    ) -> RiskEntry:  # fmt: skip
        outcome, saved = await self.entries.change(
            actor.tenant_id, actor.team_id, project_id, risk_id, revision=revision, values=values, at=now_iso(),
            actor=actor.user_id, request_id=actor.request_id, action=action,
        )  # fmt: skip
        if outcome == "missing" or saved is None:
            raise NotFound(_NO_RISK)
        if outcome == "stale":
            raise Conflict(STALE, code="stale_revision", details={"revision": saved.revision})
        return entry_out(saved)

    async def edit_project(self, actor: Actor, project_id: str, body: ProjectEditIn) -> RiskProject:
        if not self.stored:
            raise sample_refusal("Projects")
        sent = body.model_dump(exclude={"revision"}, exclude_unset=True, exclude_none=True)
        await self._owner(actor, sent.get("owner"))
        values = {("owner_user_id" if k == "owner" else k): v for k, v in sent.items()}
        try:
            outcome = await self.projects.edit(
                actor.tenant_id, actor.team_id, project_id, revision=body.revision, values=values, at=now_iso(),
                actor=actor.user_id, request_id=actor.request_id,
            )  # fmt: skip
        except ProjectConflict as e:
            raise Conflict("Another project in this team has that name.", code="name_taken") from e
        if outcome == "missing":
            raise NotFound(_NO_PROJECT)
        if outcome == "stale":
            raise Conflict(STALE, code="stale_revision")
        saved = await self.projects.one(actor.tenant_id, actor.team_id, project_id)
        if saved is None:
            raise NotFound(_NO_PROJECT)
        return project_out(saved)
