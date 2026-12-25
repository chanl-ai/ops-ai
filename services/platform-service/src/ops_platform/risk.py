"""The Risk area's reads (flag risk_area): the portfolio, one project's hub and one assessment's draft.

The routes read through `RiskSource`, held on `app.state.risk_source` and chosen once by `source_for(settings)`.
`SampleRiskSource` serves a fictional portfolio from one file to every team and marks each answer `source: "sample"`;
`StoredRiskSource` serves each team's saved projects (`risk_projects`) and answers `"stored"`. The install reads one or
the other, never both. The models below are the contract either source answers in, so the console and the SDKs do not
change when the install switches.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, cast

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ops_service_kit.http import Out
from ops_service_kit.settings import Settings

from .risk_documents import RequiredDocuments, checklist
from .store.risk_assessments import RiskAssessments
from .store.risk_drafts import RiskDrafts
from .store.risk_entries import Movement, OpenEntry, RiskEntries
from .store.risk_projects import RiskProjectRecord, RiskProjects

Source = Literal["sample", "stored"]
# The Portfolio trend's span in weeks when the caller names none, and the bounds the route accepts.
DEFAULT_WEEKS = 13
MIN_WEEKS, MAX_WEEKS = 4, 52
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
    # Projects whose risk level is high or critical, counted here so no reader sums the mix.
    high_or_critical: int | None = None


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
    # None: no project on this line has been signed off, so there is nothing to measure.
    median_days_to_sign_off: int | None


class CategoryMix(Out):
    name: str
    high: int
    medium: int
    low: int
    total: int


class Attention(Out):
    # high_no_mitigation: an open risk in the high band with no mitigation written; the saved source says this rather
    # than above_appetite_no_plan because it does not hold an appetite yet.
    kind: Literal[
        "mitigation_overdue", "above_appetite_no_plan", "exception_expiring", "waiting_on_project", "high_no_mitigation"
    ]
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
    # The fields the saved source does not measure yet, by reply name; each reads 0. None on the sample source. A
    # business line with nothing to measure says so itself, with a null median.
    not_tracked: list[str] | None = None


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
    # The stats the saved source does not measure yet, by reply name; each reads 0. None on the sample source.
    not_tracked: list[str] | None = None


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

    # weeks: how many weeks of the opened and closed trend to answer, ending with the current week.
    async def portfolio(self, tenant_id: str, team_id: str, weeks: int = DEFAULT_WEEKS) -> RiskPortfolio: ...

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None: ...

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None: ...

    # None when the team holds no such project, or on the sample install, which keeps no documents.
    async def required_documents(self, tenant_id: str, team_id: str, project_id: str) -> RequiredDocuments | None: ...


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

    async def portfolio(self, tenant_id: str, team_id: str, weeks: int = DEFAULT_WEEKS) -> RiskPortfolio:
        del tenant_id, team_id, weeks  # the sample file holds one fixed trend
        p = self.data.portfolio
        rows = sorted((x.row() for x in self.data.projects), key=lambda r: _residual_rank(r.residual))
        return RiskPortfolio(
            source="sample",
            summary=p.summary.model_copy(update={"high_or_critical": p.residual_mix.critical + p.residual_mix.high}),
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

    async def required_documents(self, tenant_id: str, team_id: str, project_id: str) -> RequiredDocuments | None:
        del tenant_id, team_id, project_id
        return None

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


# What the saved source answers 0 for because the install does not measure it yet, by reply field name: summary and
# stats fields, plus each project row's documentsApproved and documentsRequired.
_PORTFOLIO_NOT_TRACKED = (
    "aboveAppetite", "aboveAppetiteChange", "documentsApproved", "documentsRequired", "openRisksChange",
    "previousMedianDaysToSignOff",
)  # fmt: skip
_HUB_NOT_TRACKED = ("aboveAppetite",)


def _days_since(at: str | None, day: date) -> int:
    """Whole days from a saved timestamp's date to `day`; 0 when the timestamp is missing."""
    return (day - datetime.fromisoformat(at).date()).days if at else 0


def _median_days(projects: list[RiskProjectRecord]) -> int | None:
    """The median whole days from sign-off request to approval over the projects that carry an approval, or None when
    none does. A reopened project's approval time is cleared, so it counts again only once approved again; a project
    approved the day it was sent counts as 0."""
    days = [
        (datetime.fromisoformat(p.approved_at) - datetime.fromisoformat(p.sign_off_requested_at)).days
        for p in projects
        if p.approved_at and p.sign_off_requested_at and p.approved_at >= p.sign_off_requested_at
    ]
    return round(statistics.median(days)) if days else None


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _weeks(moved: list[Movement], first: date, count: int) -> list[RiskWeek]:
    """Risks opened and closed in each of `count` weeks from the Monday `first`, every week listed even when empty."""
    opened: Counter[date] = Counter()
    closed: Counter[date] = Counter()
    for m in moved:
        opened[_monday(datetime.fromisoformat(m.created_at).date())] += 1
        if m.closed_at:
            closed[_monday(datetime.fromisoformat(m.closed_at).date())] += 1
    days = [first + timedelta(weeks=i) for i in range(count)]
    return [RiskWeek(week_of=w, opened=opened[w], closed=closed[w]) for w in days]


# The Portfolio lists at most this many items needing a decision, worst first.
_ATTENTION_LIMIT = 20


def _attention(
    risks: list[OpenEntry], questions: list[tuple[str, str | None]], projects: dict[str, RiskProjectRecord], day: date
) -> list[Attention]:
    """What the second line owes an answer on, from saved rows only: overdue mitigations (oldest due date first),
    high-band risks with no mitigation written, and questions waiting on a project team for over a week."""
    today = day.isoformat()

    def owner(pid: str) -> str:
        p = projects.get(pid)
        return (p.owner_name if p else None) or FORMER_MEMBER

    def name(pid: str) -> str:
        p = projects.get(pid)
        return p.name if p else ""

    items: list[tuple[tuple[int, str], Attention]] = []
    for e in risks:
        if e.due_on is not None and e.due_on < today:
            late = (day - date.fromisoformat(e.due_on[:10])).days
            items.append(((0, e.due_on), Attention(
                kind="mitigation_overdue", title=e.title or "Untitled risk", project_id=e.project_id,
                detail=f"{name(e.project_id)}: mitigation due {e.due_on[:10]}, {late} days late",
                owner=owner(e.project_id),
            )))  # fmt: skip
        elif _band(e.score) == "high" and not (e.mitigation or "").strip():
            items.append(((1, f"{-e.score:03d}"), Attention(
                kind="high_no_mitigation", title=e.title or "Untitled risk", project_id=e.project_id,
                detail=f"{name(e.project_id)}: scored {e.score} with no mitigation written", owner=owner(e.project_id),
            )))  # fmt: skip
    waiting: Counter[str] = Counter()
    oldest: dict[str, str] = {}
    for pid, at in questions:
        if _days_since(at, day) > 7 and at:
            waiting[pid] += 1
            oldest[pid] = min(oldest.get(pid, at), at)
    for pid, n in waiting.items():
        items.append(((2, oldest[pid]), Attention(
            kind="waiting_on_project", title=f"{n} {'question' if n == 1 else 'questions'} waiting on the project team",
            project_id=pid, detail=f"{name(pid)}: oldest sent {oldest[pid][:10]}", owner=owner(pid),
        )))  # fmt: skip
    return [a for _, a in sorted(items, key=lambda x: x[0])][:_ATTENTION_LIMIT]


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
    """Each team's saved projects (`risk_projects`), their open risks (`risk_entries`) and the questions waiting on them
    (`risk_assessments`), counted here from the saved rows. What the install does not measure yet (risk appetite,
    documents, change since last quarter) reads 0 and is named in `not_tracked`; nothing sample is mixed in, and each
    answer says `stored`."""

    store: RiskProjects
    entries: RiskEntries
    assessments: RiskAssessments
    # The day overdue mitigations and week-old questions are judged on; tests pass a fixed day.
    today: Callable[[], date] = field(default=date.today)

    async def portfolio(self, tenant_id: str, team_id: str, weeks: int = DEFAULT_WEEKS) -> RiskPortfolio:
        saved = await self.store.of_team(tenant_id, team_id)
        open_risks = await self.entries.open_of_team(tenant_id, team_id)
        questions = await self.assessments.waiting_questions(tenant_id, team_id)
        by_project: dict[str, list[OpenEntry]] = {}
        for e in open_risks:
            by_project.setdefault(e.project_id, []).append(e)
        rows = sorted((_row(p, by_project.get(p.id)) for p in saved), key=lambda r: _residual_rank(r.residual))
        mix = Counter(r.residual for r in rows)
        day = self.today()
        today = day.isoformat()
        overdue = [e for e in open_risks if e.due_on is not None and e.due_on < today]
        median = _median_days(saved)
        not_tracked = [*_PORTFOLIO_NOT_TRACKED, *(["medianDaysToSignOff"] if median is None else [])]
        lines: dict[str, list[RiskProjectRecord]] = {}
        for p in saved:
            if p.business_line:
                lines.setdefault(p.business_line, []).append(p)
        bands: dict[str, Counter[str]] = {}
        for e in open_risks:
            bands.setdefault(e.category, Counter())[_band(e.score)] += 1
        origins = Counter(e.origin for e in open_risks)
        first_week = _monday(day) - timedelta(weeks=weeks - 1)
        moved = await self.entries.movements_since(tenant_id, team_id, first_week.isoformat())
        names = {p.id: p for p in saved}
        return RiskPortfolio(
            source="stored",
            summary=RiskSummary(
                open_risks=len(open_risks),
                open_risks_change=0,
                above_appetite=0,
                above_appetite_change=0,
                projects_in_review=sum(r.status == "in_review" for r in rows),
                projects_using_ai=sum(r.uses_ai for r in rows),
                median_days_to_sign_off=median or 0,
                previous_median_days_to_sign_off=0,
                mitigations_overdue=len(overdue),
                projects_with_overdue_mitigations=len({e.project_id for e in overdue}),
                open_questions=len(questions),
                questions_older_than_a_week=sum(_days_since(at, day) > 7 for _, at in questions),
                high_or_critical=mix["critical"] + mix["high"],
            ),
            residual_mix=LevelMix(
                critical=mix["critical"], high=mix["high"], medium=mix["medium"], low=mix["low"], total=len(rows)
            ),
            origin=OriginMix(internal=origins["internal"], third_party=origins["third_party"], total=len(open_risks)),
            weeks=_weeks(moved, first_week, weeks),
            business_lines=[
                BusinessLine(
                    name=n,
                    projects=len(each),
                    open_risks=sum(len(by_project.get(p.id, [])) for p in each),
                    above_appetite=0,
                    median_days_to_sign_off=_median_days(each),
                )
                for n, each in sorted(lines.items())
            ],
            categories=[
                CategoryMix(name=n, high=b["high"], medium=b["medium"], low=b["low"], total=b.total())
                for n, b in sorted(bands.items())
            ],
            attention=_attention(open_risks, questions, names, day),
            projects=rows,
            not_tracked=not_tracked,
        )

    async def project_hub(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectHub | None:
        p = await self.store.one(tenant_id, team_id, project_id)
        if p is None:
            return None
        risks = await self.entries.open_of_project(tenant_id, team_id, project_id)
        questions = await self.assessments.waiting_questions(tenant_id, team_id, project_id)
        docs = await self._documents(tenant_id, team_id, p)
        row = _row(p, risks).model_copy(
            update={"documents_approved": docs.approved, "documents_required": docs.required}
        )
        scores: dict[str, list[int]] = {}
        for e in risks:
            scores.setdefault(e.category, []).append(e.score)
        return RiskProjectHub(
            source="stored",
            project=row,
            stats=ProjectStats(
                residual=cast(Level | None, p.residual),
                above_appetite=0,
                risks=len(risks),
                internal_risks=row.internal_risks,
                third_party_risks=row.third_party_risks,
                documents_approved=docs.approved,
                documents_required=docs.required,
                documents_in_review=docs.in_review,
                documents_drafting=docs.drafting,
                # A waiting question is sent to the project team, so each one waits on the project.
                open_questions=len(questions),
                questions_waiting_on_project=len(questions),
            ),
            categories=[
                ProjectCategory(name=n, risks=len(each), residual=_band(max(each)))
                for n, each in sorted(scores.items())
            ],
            document_groups=[
                DocumentGroup(
                    trigger=g.trigger,
                    approved=sum(d.status == "approved" for d in g.documents),
                    required=len(g.documents),
                )
                for g in docs.groups
            ],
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
            not_tracked=list(_HUB_NOT_TRACKED),
        )  # fmt: skip

    async def required_documents(self, tenant_id: str, team_id: str, project_id: str) -> RequiredDocuments | None:
        p = await self.store.one(tenant_id, team_id, project_id)
        return None if p is None else await self._documents(tenant_id, team_id, p)

    async def _documents(self, tenant_id: str, team_id: str, p: RiskProjectRecord) -> RequiredDocuments:
        """The one reader of a project's required documents, so the hub's counts and the documents route agree."""
        latest = await self.assessments.latest(tenant_id, team_id, p.id)
        a = latest.assessment if latest else None
        reviews = a.reviews if a else []
        drafted = a is not None and await RiskDrafts(self.store).of_assessment(tenant_id, team_id, a.id) is not None
        signing = next((r for r in reversed(reviews) if r.get("kind") == "sign_off"), None)
        return checklist(
            uses_ai=p.uses_ai,
            answers=a.answers if a else None,
            reviews=reviews,
            approved=p.approved_at is not None,
            sign_off_waiting=signing is not None and signing.get("status") == "waiting",
            has_draft=drafted,
        )

    async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None:
        del tenant_id, team_id, assessment_id
        return None


def source_for(
    settings: Settings, store: RiskProjects, entries: RiskEntries, assessments: RiskAssessments
) -> RiskSource:
    """The one place the Risk area's source is chosen (settings.risk_source)."""
    match settings.risk_source:
        case "sample":
            return SampleRiskSource.from_file(settings.risk_sample_file)
        case "stored":
            return StoredRiskSource(store, entries, assessments)


def risk_source(request: Request) -> RiskSource:
    return cast(RiskSource, request.app.state.risk_source)
