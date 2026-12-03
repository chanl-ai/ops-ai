"""The Risk area (flag risk_area): the portfolio, the overview, one project's hub and one assessment's draft, and the
hub's and the draft's actions (ask the knowledge, accept, rewrite or regenerate a drafted risk, ask about a question).

The routes read through `RiskSource`, held on `app.state.risk_source` and chosen once by `source_for(settings)`. The one
source today, `SampleRiskSource`, serves a fictional portfolio from one file to every team and marks each answer
`source: "sample"`; its writes keep nothing, so their replies say `"sample"` too. A source over stored assessments
replaces it in `source_for` alone, and answers `"stored"`. The models below are the contract either source answers in,
so the console and the SDKs do not change when it does. Citations take kb-service's `PlaygroundCitation` shape, so a
stored source returns a knowledge base's query results as they are.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, Self, cast

from fastapi import Request
from pydantic import BaseModel, ConfigDict, model_validator
from pydantic.alias_generators import to_camel

from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import Out
from ops_service_kit.settings import Settings

Source = Literal["sample", "stored"]
Level = Literal["high", "medium", "low"]
ProjectStatus = Literal["scoping", "drafting", "in_review", "evidence_gaps", "mitigation_overdue", "approved"]
AssessmentStatus = Literal["not_started", "drafting", "in_review", "approved"]
# What the overview's heat map counts: open risks, those above the team's appetite, or those with an overdue mitigation.
Metric = Literal["open", "above_appetite", "overdue"]
# The longest range the overview reads, in months.
MAX_RANGE_MONTHS = 13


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


class HeatCell(Out):
    """One cell of the 5x5 residual heat map: how many risks sit at this likelihood and impact (1 low, 5 high)."""

    likelihood: int
    impact: int
    count: int


class RiskOverview(Out):
    source: Source
    from_date: date
    to_date: date
    metric: Metric
    summary: RiskSummary
    # The weeks whose start falls in the range, oldest first.
    weeks: list[RiskWeek]
    # All 25 cells, likelihood then impact ascending, counting `metric`.
    heat_map: list[HeatCell]
    business_lines: list[BusinessLine]
    categories: list[CategoryMix]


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


class RiskCitation(Out):
    """A passage an answer or a drafted risk cites, numbered as the text cites it: kb-service's PlaygroundCitation."""

    n: int
    document_id: str
    title: str
    section: str
    page: int | None = None
    version: str
    snippet: str


class DraftRisk(Out):
    id: str
    risk: str
    cause: str
    consequence: str
    citations: list[RiskCitation]
    # supported: the citations agree; conflict: the sources disagree; none: nothing found, so it goes out as a question.
    evidence: Literal["supported", "conflict", "none"]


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
    # Every passage the risks cite, once each, by number.
    evidence: list[RiskCitation]


def _cited(answer: str, citations: list[RiskCitation]) -> None:
    """Every [n] the text names is a citation the reply carries, so no number points at nothing."""
    have = {c.n for c in citations}
    if missing := sorted({int(n) for n in re.findall(r"\[(\d+)\]", answer)} - have):
        raise ValueError(f"the answer cites [{missing[0]}], which is not among its citations")


class RiskAnswer(Out):
    """A cited answer to a question, from the risk knowledge (the hub's question box) or for one draft question."""

    source: Source
    question: str
    # The answer's text; [n] names citation n.
    answer: str
    citations: list[RiskCitation]
    # True when nothing in the knowledge answers it; the text then says so.
    no_answer: bool

    @model_validator(mode="after")
    def _every_number_cited(self) -> Self:
        _cited(self.answer, self.citations)
        return self


class RiskDecision(Out):
    """A drafted risk accepted by the second line. From the sample source it is not kept (`source: "sample"`)."""

    source: Source
    assessment_id: str
    risk_id: str
    decision: Literal["accepted"]


class RiskDraftChange(Out):
    """A drafted risk rewritten or regenerated: the new version. From the sample source it is not kept."""

    source: Source
    assessment_id: str
    risk: DraftRisk


class RiskSource(Protocol):
    """Where the Risk area's answers come from. None means no such record in the caller's team. A write is given the
    draft the route read for the acting team, so it never reaches a draft of another team."""

    async def portfolio(self, tenant_id: str, team_id: str) -> RiskPortfolio: ...

    async def overview(
        self, tenant_id: str, team_id: str, *, start: date | None, end: date | None, metric: Metric
    ) -> RiskOverview: ...

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None: ...

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None: ...

    async def answer(self, tenant_id: str, team_id: str, question: str) -> RiskAnswer: ...

    async def ask(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, question_id: str, question: str
    ) -> RiskAnswer: ...

    async def decide(self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str) -> RiskDecision: ...

    async def rewrite(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str, instruction: str
    ) -> RiskDraftChange: ...

    async def regenerate(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str
    ) -> RiskDraftChange: ...


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    days = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(d.day, days))


def check_range(start: date, end: date) -> None:
    """400 when the range runs backwards or is longer than `MAX_RANGE_MONTHS`; every source checks the range it
    resolved, so a default filled in for one end is checked as well."""
    if start > end:
        raise ValidationFailed("The range's start is after its end.")
    if end > _add_months(start, MAX_RANGE_MONTHS):
        raise ValidationFailed(f"A range is at most {MAX_RANGE_MONTHS} months.")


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


class _SeedOverview(_Seed):
    # Per metric, five rows (likelihood 1 to 5) of five counts (impact 1 to 5).
    heat_maps: dict[Metric, list[list[int]]]

    @model_validator(mode="after")
    def _five_by_five(self) -> Self:
        for metric, rows in self.heat_maps.items():
            if len(rows) != 5 or any(len(r) != 5 for r in rows):
                raise ValueError(f"the {metric} heat map is not five rows of five")
        return self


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
    evidence: list[RiskCitation]
    # What a rewrite or a regenerate answers for a risk, by its id; a risk with none answers itself.
    revisions: list[DraftRisk] = []


class _SeedAnswer(_Seed):
    # The first answer with a keyword in the question answers it; the last, with none, answers any other question.
    keywords: list[str]
    answer: str
    citations: list[RiskCitation]

    @model_validator(mode="after")
    def _every_number_cited(self) -> Self:
        _cited(self.answer, self.citations)
        return self


class _SampleFile(_Seed):
    portfolio: _SeedPortfolio
    overview: _SeedOverview
    sources: list[KnowledgeSource]
    projects: list[_SeedProject]
    drafts: list[_SeedDraft]
    answers: list[_SeedAnswer]


_RESIDUAL_ORDER: dict[str, int] = {"high": 0, "medium": 1, "low": 2}


@dataclass(frozen=True)
class SampleRiskSource:
    """The fictional portfolio in one file, the same for every team; read once, at start, so a bad file stops the
    service instead of failing the first request. Its writes keep nothing and say so (`source: "sample"`)."""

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

    async def overview(
        self, tenant_id: str, team_id: str, *, start: date | None, end: date | None, metric: Metric
    ) -> RiskOverview:
        del tenant_id, team_id
        p = self.data.portfolio
        # With no range, the sample's own weeks.
        start = start or p.weeks[0].week_of
        end = end or p.weeks[-1].week_of + timedelta(days=6)
        check_range(start, end)
        rows = self.data.overview.heat_maps[metric]
        return RiskOverview(
            source="sample",
            from_date=start,
            to_date=end,
            metric=metric,
            summary=p.summary,
            weeks=[w for w in p.weeks if start <= w.week_of <= end],
            heat_map=[
                HeatCell(likelihood=lk + 1, impact=im + 1, count=count)
                for lk, row in enumerate(rows)
                for im, count in enumerate(row)
            ],
            business_lines=p.business_lines,
            categories=p.categories,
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
        return RiskAssessmentDraft(
            source="sample", project_name=project.name, **found.model_dump(exclude={"revisions"})
        )

    def _answer(self, question: str) -> RiskAnswer:
        q = question.lower()
        found = next((a for a in self.data.answers if any(k in q for k in a.keywords)), self.data.answers[-1])
        return RiskAnswer(
            source="sample", question=question, answer=found.answer, citations=found.citations, no_answer=False
        )

    async def answer(self, tenant_id: str, team_id: str, question: str) -> RiskAnswer:
        del tenant_id, team_id
        return self._answer(question)

    async def ask(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, question_id: str, question: str
    ) -> RiskAnswer:
        del tenant_id, team_id, draft, question_id
        return self._answer(question)

    async def decide(self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str) -> RiskDecision:
        del tenant_id, team_id
        return RiskDecision(source="sample", assessment_id=draft.id, risk_id=risk_id, decision="accepted")

    def _revised(self, draft: RiskAssessmentDraft, risk_id: str) -> RiskDraftChange:
        seeded = next((d for d in self.data.drafts if d.id == draft.id), None)
        revisions = seeded.revisions if seeded else []
        risk = next((r for r in revisions if r.id == risk_id), None) or next(r for r in draft.risks if r.id == risk_id)
        return RiskDraftChange(source="sample", assessment_id=draft.id, risk=risk)

    async def rewrite(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str, instruction: str
    ) -> RiskDraftChange:
        del tenant_id, team_id, instruction
        return self._revised(draft, risk_id)

    async def regenerate(
        self, tenant_id: str, team_id: str, draft: RiskAssessmentDraft, risk_id: str
    ) -> RiskDraftChange:
        del tenant_id, team_id
        return self._revised(draft, risk_id)


def source_for(settings: Settings) -> RiskSource:
    """The one place the Risk area's source is chosen (settings.risk_source)."""
    match settings.risk_source:
        case "sample":
            return SampleRiskSource.from_file(settings.risk_sample_file)


def risk_source(request: Request) -> RiskSource:
    return cast(RiskSource, request.app.state.risk_source)
