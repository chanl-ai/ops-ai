"""Knowledge for agents: the knowledge bases a thread may search, and the passages a turn cites.

`KbService` asks kb-service, with a service token holding `knowledge:view` and naming the tenant and team of the request
or run: GET /v1/knowledge-bases/refs for the knowledge bases, POST /v1/knowledge-bases/search for passages. It searches
only the ids it is handed, which are the thread's, already checked against the agent's grants (api/routers/chat.py).
When kb-service cannot answer, the turn says knowledge is unavailable rather than answer uncited.

With no kb-service configured, `NoKnowledgeService` answers every knowledge request as unavailable: a stack set up
without one says so in its replies rather than answering from anywhere else. Tests inject a stand-in through
create_app's `knowledge` (tests/knowledge_fixture.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, cast

from ops_agent_kernel.ports import KnowledgeUnavailableError
from ops_agent_kernel.types import BaseAnswer, KnowledgeFound, Passage
from ops_contracts.knowledge_answer import NOTHING_ANSWERS, LaneSkipped, cut_short, search_note
from ops_engine.ports import outside_call
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.errors import ApiError
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger

from ..store.tenancy import current_tenant

log = get_logger("ops_agents.knowledge")

# Follows what the model is told of weak passages. Every message is searched, requests included, and a model told
# that the bases hold no answer turns down a booking it has the tool for.
_QUESTIONS_ONLY = (
    " This is about questions only: when the message asks you to do something, do it with your tools as you would "
    "without this note."
)


@dataclass(frozen=True)
class KbRef:
    id: str
    name: str


class KnowledgeBases(Protocol):
    async def bases(self) -> list[KbRef]: ...


class Knowledge(KnowledgeBases, Protocol):
    """Both halves an agents-service needs: the knowledge bases a thread may name, and the passages a turn cites."""

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]: ...


class KnowledgeUnavailable(ApiError):
    status = 503
    code = "knowledge_unavailable"


class KbService:
    def __init__(self, kb: ServiceClient) -> None:
        """`kb` calls kb-service as this service for the current tenant and team (api/app.py)."""
        self.kb = kb

    async def bases(self) -> list[KbRef]:
        try:
            rows = cast(list[Json], await self.kb.get("/v1/knowledge-bases/refs"))
        except (ServiceCallError, ServiceUnreachable) as e:
            raise KnowledgeUnavailable(
                "The knowledge service cannot be reached, so the knowledge bases are unknown. Try again shortly."
            ) from e
        return [KbRef(str(b["id"]), str(b["name"])) for b in rows]

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        # No count: the bases' own retrieval settings decide how many passages return.
        body = {"kbIds": kb_ids, "question": query}
        try:
            with outside_call():
                found = cast(Json, await self.kb.post("/v1/knowledge-bases/search", body))
        except (ServiceCallError, ServiceUnreachable) as e:
            log.warning("knowledge_unavailable", tenant=current_tenant(), error=type(e).__name__)
            raise KnowledgeUnavailableError("kb-service did not answer") from e
        passages = [
            Passage(
                document_id=str(p["itemId"]),
                title=str(p["title"]),
                section=str(p["section"]),
                version=str(p["version"]),
                text=str(p["text"]),
                kb_id=str(p["kbId"]),
                page=cast(int | None, p.get("page")),
                piece_number=cast(int | None, p.get("pieceNumber")),
                verified=bool(p.get("verified")) and not p.get("reviewOverdue"),
                review_overdue=bool(p.get("reviewOverdue")),
            )
            for p in cast(list[Json], found["passages"])
        ]
        # Each base's answer settings, which the kernel applies to the answer written from these passages.
        answers = cast(dict[str, Json], found.get("answers") or {})
        skipped = cast(list[LaneSkipped], cast(Json, found.get("lanes") or {}).get("skipped") or [])
        note = search_note(found.get("noAnswer") is True, skipped, listed=bool(passages))
        # Every message is searched, so one no passage came near (a greeting) is not told that nothing answers it.
        note = "" if note in ("", NOTHING_ANSWERS) else note + _QUESTIONS_ONLY
        rules = {k: BaseAnswer.of(a) for k, a in answers.items()}
        return KnowledgeFound(passages, rules, note=note, cut_short=cut_short(row["reason"] for row in skipped))


class NoKnowledgeService:
    """No kb-service configured: knowledge bases are unknown (503) and every search is unavailable."""

    async def bases(self) -> list[KbRef]:
        raise KnowledgeUnavailable("No knowledge service is configured for this stack (OPS_KB_URL).")

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        raise KnowledgeUnavailableError("no knowledge service is configured")
