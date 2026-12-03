"""The Risk area's reads (flag risk_area): the portfolio, one project's hub and one assessment's draft.

The routes read through `RiskSource`, held on `app.state.risk_source` and chosen once by `source_for(settings)`. The one
source today, `SampleRiskSource`, serves a fictional portfolio from one file to every team and marks each answer
`source: "sample"`; a source over stored assessments replaces it in `source_for` alone, and answers `"stored"`. The
models below are the contract either source answers in, so the console and the SDKs do not change when it does.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol, cast

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ops_service_kit.http import Out
from ops_service_kit.settings import Settings

Source = Literal["sample", "stored"]
Level = Literal["high", "medium", "low"]
ProjectStatus = Literal["scoping", "drafting", "in_review", "evidence_gaps", "mitigation_overdue", "approved"]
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
    residual: Level
    internal_risks: int
    third_party_risks: int
    documents_approved: int
    documents_required: int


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
    residual: Level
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


_RESIDUAL_ORDER: dict[str, int] = {"high": 0, "medium": 1, "low": 2}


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
        rows = sorted((x.row() for x in self.data.projects), key=lambda r: _RESIDUAL_ORDER[r.residual])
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


def source_for(settings: Settings) -> RiskSource:
    """The one place the Risk area's source is chosen (settings.risk_source)."""
    match settings.risk_source:
        case "sample":
            return SampleRiskSource.from_file(settings.risk_sample_file)


def risk_source(request: Request) -> RiskSource:
    return cast(RiskSource, request.app.state.risk_source)
