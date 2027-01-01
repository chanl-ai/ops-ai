"""The Ask in AI Risk: one written answer over a project's documents and the Policy library, or over the library alone.

Both routes resolve the base ids and forward to kb-service's one answer route as the person (`as_person`), which reads
the first base it is given or refuses it as unknown, reads a second only when the person can read it, and lists the
bases it read. So the project's base always goes first: a deleted project base answers 409 `project_base_deleted` and
never an answer from the corpus alone. The corpus alone is the first base of the portfolio's Ask, so an unreadable
corpus answers 409 `corpus_missing`. When the project's Ask finds the corpus missing from `read`, it answers from the
project's base with a notice. No second request is made, and no other service is called inside a platform
transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import Field

from ops_identity.client import ServiceCallError, ServiceUnreachable
from ops_service_kit.errors import Conflict, NotFound, ServiceUnavailable, TooManyRequests
from ops_service_kit.http import In, Out

from .as_person import KbAnswer, KbCitation, Person, PersonCalls
from .risk_corpus import NO_VIEW, TeamCorpus
from .store.members import Actor
from .store.risk_projects import RiskProjects

HOUR = timedelta(hours=1)


def iso(t: datetime) -> str:
    """The audit log's time format (ops_service_kit.ids.now_iso), so stored times compare as strings in time order."""
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


CitationRole = Literal["project", "corpus"]
LABELS: dict[CitationRole, str] = {"project": "Project documents", "corpus": "Policy library"}

NO_CORPUS = (
    "No Policy library yet, so answers come from this project's documents only. A team admin sets it up in Settings, "
    "AI Risk."
)
CORPUS_UNREADABLE = (
    "The Policy library could not be read, so answers come from this project's documents only. A team admin can set "
    "it up again in Settings, AI Risk."
)


class RiskAskIn(In):
    question: str = Field(min_length=1, max_length=500)


class RiskCitation(Out):
    """A passage the answer cites, numbered as the answer cites it, and the base it came from."""

    n: int
    kb_id: str
    # Which of the two bases that is, so no screen has to match ids: Project documents or Policy library.
    role: CitationRole
    label: str
    document_id: str
    title: str
    section: str
    page: int | None
    piece_number: int | None
    version: str
    verified: bool | None = None
    review_overdue: bool | None = None
    snippet: str


class RiskAnswer(Out):
    id: str
    question: str
    answer: str
    citations: list[RiskCitation]
    # The bases read, in the order asked.
    read: list[str]
    # Set when nothing in the documents answers the question, so `answer` is the base's own no-answer message.
    no_answer: bool | None
    # Why no answer was written though one was asked for; the citations are then the passages that matched.
    answer_skipped: str | None
    shape: str
    # Said when the answer is narrower than asked: no corpus yet, or the corpus could not be read.
    notice: str | None


def _cite(c: KbCitation, corpus: str | None) -> RiskCitation:
    role: CitationRole = "corpus" if c.kb_id == corpus else "project"
    return RiskCitation(
        n=c.n,
        kb_id=c.kb_id,
        role=role,
        label=LABELS[role],
        document_id=c.document_id,
        title=c.title,
        section=c.section,
        page=c.page,
        piece_number=c.piece_number,
        verified=c.verified,
        review_overdue=c.review_overdue,
        version=c.version,
        snippet=c.snippet,
    )


def _out(answer: KbAnswer, corpus: str | None, notice: str | None) -> RiskAnswer:
    return RiskAnswer(
        id=answer.id,
        question=answer.question,
        answer=answer.answer,
        citations=[_cite(c, corpus) for c in answer.citations],
        read=answer.read,
        no_answer=answer.no_answer,
        answer_skipped=answer.answer_skipped,
        shape=answer.shape,
        notice=notice,
    )


@dataclass
class Asking:
    projects: RiskProjects
    corpus: TeamCorpus
    asks_per_hour: int

    async def counted(self, actor: Actor, target: tuple[str, str], count: int = 1) -> None:
        """Writes one Ask audit entry per question, or refuses all `count` with 429 `ask_limit` when they would take the
        person past `asks_per_hour` questions in the last hour; either way before Knowledge is asked. A draft counts
        each of its questions here, so one counter covers Ask and drafts. The entry names the base asked, never the
        question, which may hold a customer's details."""
        now = datetime.now(UTC)
        oldest = await self.projects.note_ask(
            actor.tenant_id,
            actor.team_id,
            actor=actor.user_id,
            target=target,
            since=iso(now - HOUR),
            most=self.asks_per_hour,
            request_id=actor.request_id,
            count=count,
        )
        if oldest is None:
            return
        wait = max(1, int((datetime.fromisoformat(oldest) + HOUR - now).total_seconds()) + 1)
        raise TooManyRequests(
            f"You have asked {self.asks_per_hour} questions in the last hour, the most one person may ask. "
            f"Try again in {-(-wait // 60)} minutes.",
            code="ask_limit",
            retry_after_s=wait,
        )

    async def project(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], project_id: str, question: str
    ) -> RiskAnswer:
        """The project's base first, then the corpus when the team has one."""
        self._saved()
        found = await self.projects.one(actor.tenant_id, actor.team_id, project_id)
        if found is None:
            raise NotFound("No risk project with that id in this team.")
        await self.counted(actor, ("risk_project", project_id))
        corpus = await self.corpus.held(actor)
        try:
            answer = await self.answer(person, calls_of(), [found.kb_id, *([corpus] if corpus else [])], question)
        except ServiceCallError as e:
            if e.status == 404:
                raise Conflict(
                    "This project's documents were deleted in Knowledge. They cannot be restored yet.",
                    code="project_base_deleted",
                ) from None
            raise
        notice = NO_CORPUS if corpus is None else (None if corpus in answer.read else CORPUS_UNREADABLE)
        return _out(answer, corpus, notice)

    async def portfolio(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], question: str
    ) -> RiskAnswer:
        """The corpus alone, never a project's base."""
        self._saved()
        corpus = await self.corpus.held(actor)
        if corpus is None:
            raise Conflict(
                "No Policy library yet. Add your policies first: a team admin sets it up in Settings, AI Risk.",
                code="corpus_not_set",
            )
        await self.counted(actor, ("risk_library", actor.team_id))
        try:
            answer = await self.answer(person, calls_of(), [corpus], question)
        except ServiceCallError as e:
            if e.status == 404:
                raise Conflict(
                    "The Policy library could not be read. A team admin can set it up again in Settings, AI Risk.",
                    code="corpus_missing",
                ) from None
            raise
        return _out(answer, corpus, None)

    def _saved(self) -> None:
        if not self.corpus.stored:
            raise Conflict(
                "Ask works on saved projects only. Ask whoever runs your install to switch AI Risk to saved data.",
                code="sample_source",
            )

    @staticmethod
    async def answer(person: Person, calls: PersonCalls, kb_ids: list[str], question: str) -> KbAnswer:
        try:
            return await calls.answer_over(person, kb_ids, question)
        except ServiceUnreachable as e:
            raise ServiceUnavailable(
                "No answer was written because Knowledge did not answer in time. Try again in a minute.",
                code="knowledge_unavailable",
            ) from e
        except ServiceCallError as e:
            if e.status == 403:
                e.message = NO_VIEW
            raise
