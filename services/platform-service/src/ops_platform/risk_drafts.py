"""Drafted risks for one assessment: make or remake the draft, read it, and accept, rewrite, regenerate or send one
item as a question.

A draft asks Knowledge one fixed question per risk category, over the project's documents and the Policy library, as
the officer (`as_person`), so the officer's own read rights decide what can be cited. Every question counts against
the hourly ask limit, checked for all of them before any is asked. The answers are gathered before anything is saved,
at most four at once: if any fails, nothing is saved and the route answers 503 `knowledge_unavailable`. A drafted risk
proposes no category, likelihood or impact; the officer sets all three when accepting it. Nothing is written on an
install that shows sample data.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, StringConstraints

from ops_identity.client import ServiceCallError
from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import In
from ops_service_kit.ids import new_id, now_iso

from .as_person import KbAnswer, Person, PersonCalls
from .risk import DraftQuestion, DraftRisk, EvidencePassage, RiskAssessmentDraft
from .risk_ask import LABELS, Asking
from .risk_register import Origin, RiskEntry, RiskEntryIn, Score, entry_out, new_entry, sample_refusal
from .store.members import Actor
from .store.risk_assessments import new_review_id
from .store.risk_drafts import Answered, AssessmentOf, Citation, DraftRecord, Item, ItemPatch, RiskDrafts
from .store.risk_entries import RiskEntries

# One question per risk category, asked of every project. Kept beside the intake's questions; a change here changes
# every draft made after it, and the ask count of each.
DRAFT_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("Data privacy", "What personal or customer data does this system collect, keep or share, and what could go "
     "wrong with it?"),
    ("Fairness", "Could this system treat some customers or groups worse than others, and how is that checked?"),
    ("Accuracy", "Where could this system give a wrong answer or make a wrong decision, and who acts on it?"),
    ("Security", "How could this system be misused or attacked, and which controls protect it?"),
    ("Vendor dependency", "Which outside vendors or models does this system rely on, and what happens when one fails "
     "or changes?"),
    ("Oversight", "Where does a person review or override what this system does, and where does no one?"),
)  # fmt: skip
AT_ONCE = 4

DraftId = Annotated[str, StringConstraints(pattern=r"^rd_[A-Za-z0-9_-]{1,60}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]

_NO_ASSESSMENT = "No risk assessment with that id in this team."
_NO_DRAFT = "No draft for that assessment yet. Make one first."
_NO_ITEM = "No drafted risk with that id on this draft."
# Read as approved on the draft page: the officer has dealt with the item.
_DONE = ("accepted", "rewritten")


class DraftMakeIn(In):
    id: DraftId = Field(description="The draft's id (rd_...), chosen by the client so a repeat is safe.")


class DraftAcceptIn(In):
    category: Category
    likelihood: Score
    impact: Score
    origin: Origin = "internal"


class DraftRewriteIn(In):
    text: Text


class DraftAskIn(In):
    question: Question = Field(description="The question for the project team.")


def _citation(item: Item, c: Citation) -> str:
    return f"{item['id']}-{c['n']}"


def _evidence(item: Item) -> str:
    return "supported" if item["citations"] and not item.get("noAnswer") else "none"


def risk_out(item: Item) -> DraftRisk:
    """A drafted risk as the draft page reads it: the answer text as the risk, cause and consequence left empty, and
    supported when the answer cites a passage. Knowledge does not say when passages disagree, so conflict is never
    set on saved data."""
    return DraftRisk(
        id=item["id"],
        risk=item["text"],
        cause="",
        consequence="",
        citations=[_citation(item, c) for c in item["citations"]],
        evidence="supported" if _evidence(item) == "supported" else "none",
    )


def draft_out(a: AssessmentOf, d: DraftRecord) -> RiskAssessmentDraft:
    open_items = [i for i in d.items if i["verdict"] not in _DONE]
    return RiskAssessmentDraft(
        source="stored",
        id=a.id,
        project_id=a.project_id,
        project_name=a.project_name,
        kind="intake",
        title="Drafted risks",
        status="drafting" if open_items else "approved",
        answered=len(d.items) - len(open_items),
        total=len(d.items),
        documents_read=len({c["documentId"] for i in d.items for c in i["citations"]}),
        questions=[
            DraftQuestion(id=i["id"], title=i["question"], status="approved" if i["verdict"] in _DONE else "drafting")
            for i in d.items
        ],
        current_question_id=(open_items or d.items)[0]["id"],
        risks=[risk_out(i) for i in d.items],
        evidence=[
            EvidencePassage(
                citation=_citation(i, c), passage=c["snippet"], origin=f"{LABELS[c['role']]} · {c['title']}"
            )
            for i in d.items
            for c in i["citations"]
        ],
    )


def _answered(answer: KbAnswer, corpus: str | None) -> Answered:
    """The parts of one Knowledge answer a drafted item keeps, with the id of the answer it came from."""
    cites: list[Citation] = [
        {
            "n": c.n, "kbId": c.kb_id, "role": "corpus" if c.kb_id == corpus else "project",
            "documentId": c.document_id, "title": c.title, "section": c.section, "page": c.page, "snippet": c.snippet,
        }
        for c in answer.citations
    ]  # fmt: skip
    return {"text": answer.answer, "citations": cites, "kbAnswerId": answer.id, "noAnswer": bool(answer.no_answer)}


def _first(e: BaseException) -> BaseException:
    """The first failure inside a task group's exception group (groups nest when tasks start tasks)."""
    inner: tuple[BaseException, ...] = getattr(e, "exceptions", ())
    return _first(inner[0]) if inner else e


@dataclass
class Drafts:
    drafts: RiskDrafts
    entries: RiskEntries
    asking: Asking
    stored: bool

    def _saved(self) -> None:
        if not self.stored:
            raise sample_refusal("Drafts")

    async def read(self, actor: Actor, assessment_id: str) -> RiskAssessmentDraft | None:
        a = await self.drafts.assessment(actor.tenant_id, actor.team_id, assessment_id)
        d = None if a is None else await self.drafts.of_assessment(actor.tenant_id, actor.team_id, assessment_id)
        return None if a is None or d is None else draft_out(a, d)

    async def make(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], assessment_id: str, body: DraftMakeIn
    ) -> tuple[int, RiskAssessmentDraft]:
        """201 with the new draft, which replaces the previous one; 200 with it for the same make again. A repeat is
        answered before the limit is checked or Knowledge is asked."""
        self._saved()
        held = await self.drafts.by_id(actor.tenant_id, actor.team_id, body.id)
        if held is not None and held.assessment_id != assessment_id:
            raise Conflict("That draft id belongs to another assessment. Send a new id.", code="id_taken")
        a = await self.drafts.assessment(actor.tenant_id, actor.team_id, assessment_id)
        if a is None:
            raise NotFound(_NO_ASSESSMENT)
        if held is not None:
            return 200, draft_out(a, held)
        corpus = await self.asking.corpus.held(actor)
        await self.asking.counted(actor, ("risk_project", a.project_id), len(DRAFT_QUESTIONS))
        answers = await self._ask(person, calls_of(), [a.kb_id, *([corpus] if corpus else [])], DRAFT_QUESTIONS)
        items: list[Item] = [
            {"id": new_id("di"), "question": q, "verdict": "open", **_answered(answer, corpus)}
            for (_, q), answer in zip(DRAFT_QUESTIONS, answers, strict=True)
        ]
        made = DraftRecord(body.id, a.project_id, a.id, items, actor.user_id, now_iso())
        outcome = await self.drafts.save(
            actor.tenant_id, actor.team_id, made, name=a.project_name, actor=actor.user_id, request_id=actor.request_id
        )
        if outcome == "missing":
            raise NotFound(_NO_ASSESSMENT)
        if outcome == "taken":
            raise Conflict("That draft id belongs to another assessment. Send a new id.", code="id_taken")
        saved = made if outcome == "created" else await self.drafts.by_id(actor.tenant_id, actor.team_id, body.id)
        return (201 if outcome == "created" else 200), draft_out(a, saved or made)

    async def _ask(
        self, person: Person, calls: PersonCalls, kb_ids: list[str], questions: tuple[tuple[str, str], ...]
    ) -> list[KbAnswer]:
        """Every answer, at most AT_ONCE at a time; the first failure cancels the rest and is raised."""
        gate = asyncio.Semaphore(AT_ONCE)

        async def one(question: str) -> KbAnswer:
            async with gate:
                return await Asking.answer(person, calls, kb_ids, question)

        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(one(q)) for _, q in questions]
        except BaseExceptionGroup as g:
            failed = _first(g)
            if isinstance(failed, ServiceCallError) and failed.status == 404:
                raise Conflict(
                    "This project's documents were deleted in Knowledge. They cannot be restored yet.",
                    code="project_base_deleted",
                ) from None
            raise failed from None
        return [t.result() for t in tasks]

    async def _item(self, actor: Actor, assessment_id: str, item_id: str) -> tuple[DraftRecord, Item]:
        d = await self.drafts.of_assessment(actor.tenant_id, actor.team_id, assessment_id)
        if d is None:
            raise NotFound(_NO_DRAFT)
        item = next((i for i in d.items if i["id"] == item_id), None)
        if item is None:
            raise NotFound(_NO_ITEM)
        return d, item

    async def _change(
        self, actor: Actor, assessment_id: str, item_id: str, values: ItemPatch, *, action: str,
        question: dict[str, str] | None = None,
    ) -> Item:  # fmt: skip
        outcome, item = await self.drafts.change_item(
            actor.tenant_id, actor.team_id, assessment_id, item_id, values=values, action=action,
            actor=actor.user_id, request_id=actor.request_id, question=question,
        )  # fmt: skip
        if outcome == "missing" or item is None:
            raise NotFound(_NO_ITEM)
        return item

    async def accept(
        self, actor: Actor, assessment_id: str, item_id: str, body: DraftAcceptIn
    ) -> tuple[int, RiskEntry]:
        """201 with the register entry made from the item; 200 with the same entry for a second accept, which the
        entry's id (made from the item's) and the one-entry-per-item index both hold."""
        self._saved()
        d, item = await self._item(actor, assessment_id, item_id)
        if _evidence(item) == "none":
            raise Conflict(
                "Nothing in the documents supports this drafted risk, so it cannot be added. Send it to the project "
                "team as a question instead.",
                code="no_evidence",
            )
        sent = RiskEntryIn(
            id=f"re_{item_id.removeprefix('di_')}", title=(item["text"] or item["question"])[:200],
            category=body.category, origin=body.origin, likelihood=body.likelihood, impact=body.impact,
        )  # fmt: skip
        made = new_entry(actor, d.project_id, sent, draft_item_id=item_id)
        outcome, saved = await self.entries.create(
            actor.tenant_id, actor.team_id, made, actor=actor.user_id, request_id=actor.request_id
        )
        if outcome == "no_project" or saved is None:
            raise NotFound(_NO_ITEM)
        await self._change(
            actor, assessment_id, item_id, {"verdict": "accepted", "riskId": saved.id}, action="risk_draft.accept"
        )
        return (201 if outcome == "created" else 200), entry_out(saved)

    async def rewrite(self, actor: Actor, assessment_id: str, item_id: str, body: DraftRewriteIn) -> DraftRisk:
        """The officer's own text; no model call, so it is not counted against the ask limit."""
        self._saved()
        values: ItemPatch = {"text": body.text, "verdict": "rewritten"}
        return risk_out(await self._change(actor, assessment_id, item_id, values, action="risk_draft.rewrite"))

    async def regenerate(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], assessment_id: str, item_id: str
    ) -> DraftRisk:
        """Asks Knowledge the item's question again, counted once against the ask limit; the item opens again."""
        self._saved()
        _, item = await self._item(actor, assessment_id, item_id)
        a = await self.drafts.assessment(actor.tenant_id, actor.team_id, assessment_id)
        if a is None:
            raise NotFound(_NO_ASSESSMENT)
        corpus = await self.asking.corpus.held(actor)
        await self.asking.counted(actor, ("risk_project", a.project_id))
        kb_ids = [a.kb_id, *([corpus] if corpus else [])]
        (answer,) = await self._ask(person, calls_of(), kb_ids, (("", item["question"]),))
        values: ItemPatch = {**_answered(answer, corpus), "verdict": "open"}
        return risk_out(await self._change(actor, assessment_id, item_id, values, action="risk_draft.regenerate"))

    async def ask(self, actor: Actor, assessment_id: str, item_id: str, body: DraftAskIn) -> DraftRisk:
        """Opens a question review to the project team on the assessment, with its review request event; not counted
        against the ask limit. An item already sent answers 409 `already_sent`."""
        self._saved()
        _, item = await self._item(actor, assessment_id, item_id)
        if item["verdict"] == "sent":
            raise Conflict("This drafted risk was already sent to the project team.", code="already_sent")
        review = {
            "id": new_review_id(), "kind": "question", "status": "waiting", "requestedBy": actor.user_id,
            "requestedAt": now_iso(), "question": body.question,
        }  # fmt: skip
        values: ItemPatch = {"verdict": "sent", "reviewId": review["id"]}
        changed = await self._change(actor, assessment_id, item_id, values, action="risk_draft.ask", question=review)
        return risk_out(changed)
