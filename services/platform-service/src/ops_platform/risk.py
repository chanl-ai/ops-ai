"""The Risk area's reads (flag risk_area): the portfolio, one project's hub and one assessment's draft.

The routes read through `RiskSource`, held on `app.state.risk_source` and chosen once by `source_for(settings)`.
`SampleRiskSource` serves a fictional portfolio from one file to every team and marks each answer `source: "sample"`;
`StoredRiskSource` serves each team's saved projects (`risk_projects`) and answers `"stored"`. The install reads one or
the other, never both. The models below are the contract either source answers in, so the console and the SDKs do not
change when the install switches.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol, cast

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ops_service_kit.http import Out
from ops_service_kit.settings import Settings

from .store.risk_entries import OpenEntry, RiskEntries
from .store.risk_projects import RiskProjectRecord, RiskProjects

Source = Literal["sample", "stored"]
Level = Literal["critical", "high", "medium", "low"]
# changes_needed: the register changed after the project was approved, so the approval no longer covers it.
ProjectStatus = Literal[
    "scoping", "drafting", "in_review", "evidence_gaps", "mitigation_overdue", "approved", "changes_needed"
]
# What a project assesses: one of the team's agents or workflows (kept by id), an outside system, a vendor's feature
# or a model. None reads as Other.
ProjectKind = Literal["agent", "workflow", "outside_system", "vendor_feature", "model"]
AssessmentStatus = Literal["not_started", "drafting", "in_review", "approved"]


class RiskSummary(Out):
    open_risks: int
    # Change since last quarter: negative is fewer.
    open_risks_change: int
    above_appetite: int
    above_appetite_change: int
    projects_in_review: int
    projects_using_ai: int
    median_days_to_sign_off: int
    previous_median_days_to_sign_off: int
    mitigations_overdue: int
    projects_with_overdue_mitigations: int
    open_questions: int
    questions_older_than_a_week: int


class LevelMix(Out):
    # Only an assessment or a level set by hand gives critical; the sample file names none.
    critical: int = 0
    high: int
    medium: int
    low: int
    total: int


class OriginMix(Out):
    internal: int
    third_party: int
    total: int


class RiskWeek(Out):
    week_of: date
    opened: int
    closed: int


class BusinessLine(Out):
    name: str
    projects: int
    open_risks: int
    above_appetite: int
    median_days_to_sign_off: int


class CategoryMix(Out):
    name: str
    high: int
    medium: int
    low: int
    total: int


class Attention(Out):
    kind: Literal["mitigation_overdue", "above_appetite_no_plan", "exception_expiring", "waiting_on_project"]
    title: str
    project_id: str
    detail: str
    owner: str


class ProjectRow(Out):
    """One project as the portfolio lists it and as its hub names it."""

    id: str
    name: str
    business_line: str
    uses_ai: bool
    status: ProjectStatus
    # None: not rated (a saved project before its assessment).
    residual: Level | None
    internal_risks: int
    third_party_risks: int
    documents_approved: int
    documents_required: int
    # None (and every sample row): Other.
    kind: ProjectKind | None = None
    # A saved project's owner by name, "Former member" once they leave the workspace; None on sample rows.
    owner: str | None = None


class RiskPortfolio(Out):
    source: Source
    summary: RiskSummary
    residual_mix: LevelMix
    origin: OriginMix
    weeks: list[RiskWeek]
    business_lines: list[BusinessLine]
    categories: list[CategoryMix]
    attention: list[Attention]
    # Highest residual first.
    projects: list[ProjectRow]


class ProjectStats(Out):
    # None: not rated.
    residual: Level | None
    above_appetite: int
    risks: int
    internal_risks: int
    third_party_risks: int
    documents_approved: int
    documents_required: int
    documents_in_review: int
    documents_drafting: int
    open_questions: int
    questions_waiting_on_project: int


class ProjectCategory(Out):
    name: str
    risks: int
    residual: Level


class DocumentGroup(Out):
    trigger: str
    approved: int
    required: int


class ActivityItem(Out):
    person: str
    text: str
    at: datetime
    channel: Literal["chat", "email", "ops_ai"]


class AssessmentRow(Out):
    id: str
    kind: str
    title: str
    status: AssessmentStatus
    answered: int
    total: int


class KnowledgeSource(Out):
    name: str
    items: int
    weight: Literal["authoritative", "regulation", "reference"]


class RiskSubject(Out):
    """The agent or workflow a project stands for, kept by id; its name is read from agents-service when the hub
    opens. `name` is None when it could not be read; `removed` is true only when agents-service no longer has it."""

    kind: Literal["agent", "workflow"]
    id: str
    name: str | None
    removed: bool


class RiskProjectHub(Out):
    source: Source
    project: ProjectRow
    stats: ProjectStats
    categories: list[ProjectCategory]
    document_groups: list[DocumentGroup]
    activity: list[ActivityItem]
    assessments: list[AssessmentRow]
    # What the drafts answer from; policies and the taxonomy outrank past assessments.
    sources: list[KnowledgeSource]
    # A saved project's knowledge base and its subject; both null on the sample source. The team corpus is read from
    # GET /v1/risk/corpus.
    kb_id: str | None = None
    subject: RiskSubject | None = None


class DraftQuestion(Out):
    id: str
    title: str
    status: AssessmentStatus


class DraftRisk(Out):
    id: str
    risk: str
    cause: str
    consequence: str
    citations: list[str]
    # supported: the citations agree; conflict: the sources disagree; none: nothing found, so it goes out as a question.
    evidence: Literal["supported", "conflict", "none"]


class EvidencePassage(Out):
    citation: str
    passage: str
    origin: str


class RiskAssessmentDraft(Out):
    source: Source
    id: str
    project_id: str
    project_name: str
    kind: str
    title: str
    status: AssessmentStatus
    answered: int
    total: int
    documents_read: int
    questions: list[DraftQuestion]
    current_question_id: str
    risks: list[DraftRisk]
    evidence: list[EvidencePassage]


class RiskSource(Protocol):
    """Where the Risk area's answers come from. None means no such record in the caller's team."""

    async def portfolio(self, tenant_id: str, team_id: str) -> RiskPortfolio: ...

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None: ...

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None: ...


class _Seed(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore", frozen=True)


class _SeedProject(_Seed):
    id: str
    name: str
    business_line: str
    uses_ai: bool
    status: ProjectStatus
    residual: Level
    internal_risks: int
    third_party_risks: int
    above_appetite: int
    documents_approved: int
    documents_required: int
    documents_in_review: int
    documents_drafting: int
    open_questions: int
    questions_waiting_on_project: int
    categories: list[ProjectCategory]
    document_groups: list[DocumentGroup]
    activity: list[ActivityItem]
    assessments: list[AssessmentRow]

    def row(self) -> ProjectRow:
        return ProjectRow.model_validate(self.model_dump(include=set(ProjectRow.model_fields)))


class _SeedPortfolio(_Seed):
    summary: RiskSummary
    residual_mix: LevelMix
    origin: OriginMix
    weeks: list[RiskWeek]
    business_lines: list[BusinessLine]
    categories: list[CategoryMix]
    attention: list[Attention]


class _SeedDraft(_Seed):
    id: str
    project_id: str
    kind: str
    title: str
    status: AssessmentStatus
    answered: int
    total: int
    documents_read: int
    questions: list[DraftQuestion]
    current_question_id: str
    risks: list[DraftRisk]
    evidence: list[EvidencePassage]


class _SampleFile(_Seed):
    portfolio: _SeedPortfolio
    sources: list[KnowledgeSource]
    projects: list[_SeedProject]
    drafts: list[_SeedDraft]


_RESIDUAL_ORDER: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _residual_rank(level: str | None) -> int:
    """Highest first; a project not rated yet lists after every rated one."""
    return _RESIDUAL_ORDER.get(level, len(_RESIDUAL_ORDER)) if level is not None else len(_RESIDUAL_ORDER)


@dataclass(frozen=True)
class SampleRiskSource:
    """The fictional portfolio in one file, the same for every team; read once, at start, so a bad file stops the
    service instead of failing the first request."""

    data: _SampleFile

    @classmethod
    def from_file(cls, path: Path) -> SampleRiskSource:
        return cls(_SampleFile.model_validate(json.loads(path.read_text(encoding="utf-8"))))

    async def portfolio(self, tenant_id: str, team_id: str) -> RiskPortfolio:
        del tenant_id, team_id
        p = self.data.portfolio
        rows = sorted((x.row() for x in self.data.projects), key=lambda r: _residual_rank(r.residual))
        return RiskPortfolio(
            source="sample",
            summary=p.summary,
            residual_mix=p.residual_mix,
            origin=p.origin,
            weeks=p.weeks,
            business_lines=p.business_lines,
            categories=p.categories,
            attention=p.attention,
            projects=rows,
        )

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None:
        del tenant_id, team_id
        found = next((x for x in self.data.projects if x.id == project_id), None)
        if found is None:
            return None
        return RiskProjectHub(
            source="sample",
            project=found.row(),
            stats=ProjectStats(
                residual=found.residual,
                above_appetite=found.above_appetite,
                risks=found.internal_risks + found.third_party_risks,
                internal_risks=found.internal_risks,
                third_party_risks=found.third_party_risks,
                documents_approved=found.documents_approved,
                documents_required=found.documents_required,
                documents_in_review=found.documents_in_review,
                documents_drafting=found.documents_drafting,
                open_questions=found.open_questions,
                questions_waiting_on_project=found.questions_waiting_on_project,
            ),
            categories=found.categories,
            document_groups=found.document_groups,
            activity=found.activity,
            assessments=found.assessments,
            sources=self.data.sources,
        )

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None:
        del tenant_id, team_id
        found = next((d for d in self.data.drafts if d.id == assessment_id), None)
        if found is None:
            return None
        project = next(x for x in self.data.projects if x.id == found.project_id)
        return RiskAssessmentDraft(source="sample", project_name=project.name, **found.model_dump())


# Who a saved project's owner is shown as once their account is gone from the workspace; never their raw id.
FORMER_MEMBER = "Former member"
_NO_LEVELS = LevelMix(high=0, medium=0, low=0, total=0)


# The lowest score of each band on the 5 by 5 grid, highest first; risk_register uses the same.
_BANDS: tuple[tuple[int, Literal["high", "medium", "low"]], ...] = ((15, "high"), (5, "medium"), (1, "low"))


def _band(score: int) -> Literal["high", "medium", "low"]:
    return next(b for low, b in _BANDS if score >= low)


def _row(p: RiskProjectRecord, risks: list[OpenEntry] | None = None) -> ProjectRow:
    origins = Counter(e.origin for e in risks or [])
    return ProjectRow(
        id=p.id,
        name=p.name,
        business_line=p.business_line or "",
        uses_ai=p.uses_ai,
        status=cast(ProjectStatus, p.status),
        residual=cast(Level | None, p.residual),
        internal_risks=origins["internal"],
        third_party_risks=origins["third_party"],
        documents_approved=0,
        documents_required=0,
        kind=cast(ProjectKind | None, p.kind),
        owner=p.owner_name or FORMER_MEMBER,
    )


@dataclass(frozen=True)
class StoredRiskSource:
    """Each team's saved projects (`risk_projects`) and their open risks (`risk_entries`), counted here from the saved
    rows. Documents are not saved yet, so every count they feed is 0; nothing sample is mixed in, and each answer says
    `stored`."""

    store: RiskProjects
    entries: RiskEntries

    async def portfolio(self, tenant_id: str, team_id: str) -> RiskPortfolio:
        saved = await self.store.of_team(tenant_id, team_id)
        open_risks = await self.entries.open_of_team(tenant_id, team_id)
        by_project: dict[str, list[OpenEntry]] = {}
        for e in open_risks:
            by_project.setdefault(e.project_id, []).append(e)
        rows = sorted((_row(p, by_project.get(p.id)) for p in saved), key=lambda r: _residual_rank(r.residual))
        mix = Counter(r.residual for r in rows)
        lines = Counter(p.business_line for p in saved if p.business_line)
        today = date.today().isoformat()
        overdue = [e for e in open_risks if e.due_on is not None and e.due_on < today]
        bands: dict[str, Counter[str]] = {}
        for e in open_risks:
            bands.setdefault(e.category, Counter())[_band(e.score)] += 1
        origins = Counter(e.origin for e in open_risks)
        return RiskPortfolio(
            source="stored",
            summary=RiskSummary(
                open_risks=len(open_risks),
                open_risks_change=0,
                above_appetite=sum(_band(e.score) == "high" for e in open_risks),
                above_appetite_change=0,
                projects_in_review=sum(r.status == "in_review" for r in rows),
                projects_using_ai=sum(r.uses_ai for r in rows),
                median_days_to_sign_off=0,
                previous_median_days_to_sign_off=0,
                mitigations_overdue=len(overdue),
                projects_with_overdue_mitigations=len({e.project_id for e in overdue}),
                open_questions=0,
                questions_older_than_a_week=0,
            ),
            residual_mix=LevelMix(
                critical=mix["critical"], high=mix["high"], medium=mix["medium"], low=mix["low"], total=len(rows)
            ),
            origin=OriginMix(internal=origins["internal"], third_party=origins["third_party"], total=len(open_risks)),
            weeks=[],
            business_lines=[
                BusinessLine(name=n, projects=c, open_risks=0, above_appetite=0, median_days_to_sign_off=0)
                for n, c in sorted(lines.items())
            ],
            categories=[
                CategoryMix(name=n, high=b["high"], medium=b["medium"], low=b["low"], total=b.total())
                for n, b in sorted(bands.items())
            ],
            attention=[],
            projects=rows,
        )

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None:
        p = await self.store.one(tenant_id, team_id, project_id)
        if p is None:
            return None
        risks = [e for e in await self.entries.open_of_team(tenant_id, team_id) if e.project_id == project_id]
        row = _row(p, risks)
        scores: dict[str, list[int]] = {}
        for e in risks:
            scores.setdefault(e.category, []).append(e.score)
        return RiskProjectHub(
            source="stored",
            project=row,
            stats=ProjectStats(
                residual=cast(Level | None, p.residual),
                above_appetite=sum(_band(e.score) == "high" for e in risks),
                risks=len(risks),
                internal_risks=row.internal_risks,
                third_party_risks=row.third_party_risks,
                documents_approved=0,
                documents_required=0,
                documents_in_review=0,
                documents_drafting=0,
                open_questions=0,
                questions_waiting_on_project=0,
            ),
            categories=[
                ProjectCategory(name=n, risks=len(each), residual=_band(max(each)))
                for n, each in sorted(scores.items())
            ],
            document_groups=[],
            activity=[],
            assessments=[],
            sources=[],
            kb_id=p.kb_id,
            subject=(
                RiskSubject(kind=cast(Literal["agent", "workflow"], p.subject_kind), id=p.subject_id, name=None,
                            removed=False)
                if p.subject_kind and p.subject_id
                else None
            ),
        )  # fmt: skip

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None:
        del tenant_id, team_id, assessment_id
        return None


def source_for(settings: Settings, store: RiskProjects, entries: RiskEntries) -> RiskSource:
    """The one place the Risk area's source is chosen (settings.risk_source)."""
    match settings.risk_source:
        case "sample":
            return SampleRiskSource.from_file(settings.risk_sample_file)
        case "stored":
            return StoredRiskSource(store, entries)


def risk_source(request: Request) -> RiskSource:
    return cast(RiskSource, request.app.state.risk_source)
