"""The built-in Knowledge bases tool: `search_knowledge` answers from the calling team's knowledge bases with
the passages and where each came from, through kb-service's own search, called as the run's tenant and team, so another
team's knowledge base is never searched. A call names its bases (`collections`: an agent's own, which the kernel fills,
or a workflow step's); every base of the team only with `allTeamKnowledgeBases: true`, which the kernel sets for an
agent given that option and a workflow step sets on purpose. A call naming neither is refused. A call may narrow
its search as kb-service's search route allows: one `collection` of the bases' sources, metadata `filters` and a
`limit` on the passages. It runs behind
the tool gateway as the platform's local tools do, so grants, the call log and the team's rules apply as to any tool."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, cast

from ops_agent_kernel.ports import ToolOutcome
from ops_contracts.knowledge_answer import LaneSkipped, search_note
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import Json

# Every base of the team, asked for explicitly: an agent given the option (the kernel sets it) or a workflow step
# that says so.
ALL_TEAM = "allTeamKnowledgeBases"
NAME_THEM = "Name the knowledge bases to search (collections), or ask for all of the team's (allTeamKnowledgeBases)."
NO_GRANT = "Name the knowledge bases this call may search."
GRANT_GONE = "None of the knowledge bases this call was given is there any more."
# How long this tool waits for its knowledge. kb-service is told what is left of it, so a rerank ends inside it.
SEARCH_WAIT_MS = 5000
# The fewest and the most passages a call may ask for, as kb-service's search takes them.
LIMIT_MIN, LIMIT_MAX = 1, 20
BAD_LIMIT = f"limit is a whole number from {LIMIT_MIN} to {LIMIT_MAX}."
# kb-service's answers to a search it will not run: as asked (a filter it does not know), or for this caller. Its own
# code goes on to the caller. Any other failure is kb-service being down, a refused service sign-in included.
KB_REFUSES = (400, 403, 404, 409, 422)


def _failed(status: int, code: str, message: str, **beside: object) -> ToolOutcome:
    """A search that did not run. The status says why, for an agent to tell its person: 503 knowledge is down, 403 and
    404 a base the caller may not search or that is not there, and any other that the search cannot run as asked."""
    return ToolOutcome(False, {"error": {"code": code, "status": status, "message": message}, **beside})


def _refused(message: str) -> ToolOutcome:
    return _failed(422, "invalid_input", message)


@dataclass(frozen=True)
class KnowledgeGrant:
    """The bases the call's caller was given (ids or names), or every base of its team: set by the service that
    starts the call or by an MCP link's record, never read from the arguments."""

    bases: tuple[str, ...] = ()
    all_team: bool = False


def _given(bases: list[Json], grant: KnowledgeGrant) -> list[Json]:
    """The bases of the grant, in its order: that order picks the no-answer message of bases that differ. Each is
    found by id, else by its name as written, else in any letter case. Every base a name fits is kept, so a search
    that names it is asked for an id instead of reading one of them."""

    def fits(given: str) -> list[Json]:
        return (
            [b for b in bases if b["id"] == given]
            or [b for b in bases if b["name"] == given]
            or [b for b in bases if str(b["name"]).lower() == given.lower()]
        )

    return list({str(b["id"]): b for given in grant.bases for b in fits(given)}.values())


def within(limit: int) -> bool:
    return LIMIT_MIN <= limit <= LIMIT_MAX


class KnowledgeSearch:
    def __init__(self, kb: ServiceClient) -> None:
        """`kb` calls kb-service as tools-service with `knowledge:view`; each call names the run's tenant and team."""
        self.kb = kb

    async def run(
        self, arguments: Json, *, tenant: str, team: str | None, grant: KnowledgeGrant | None = None
    ) -> ToolOutcome:
        """`grant` narrows the search to what the caller was given; None narrows nothing (a person, who may already
        search every base of the team in kb-service)."""
        if not team:
            return _refused("A knowledge base belongs to a team; this call acts in none.")
        query = str(arguments.get("query") or "").strip()
        if not query:
            return _refused("Say what to search for.")
        limit = arguments.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not within(limit)):
            return _refused(BAD_LIMIT)
        # What narrows the search, sent as kb-service's search takes it; left out, the bases' own settings decide.
        narrowing: Json = {}
        if collection := str(arguments.get("collection") or "").strip():
            narrowing["collection"] = collection
        if arguments.get("filters"):
            narrowing["filters"] = arguments["filters"]
        if limit is not None:
            narrowing["limit"] = limit
        started = time.monotonic()
        try:
            bases = cast(list[Json], await self.kb.get("/v1/knowledge-bases/refs", tenant=tenant, team=team))
            named = [str(c).strip() for c in cast(list[Any], arguments.get("collections") or []) if str(c).strip()]
            if not named and arguments.get(ALL_TEAM) is not True:
                # Every caller names its bases (an agent's own, a workflow's step), or asks for the whole team's
                # explicitly; leaving them out never widens a search to every base of the team.
                return _refused(NAME_THEM)
            narrowed = grant is not None and not grant.all_team
            if grant is not None and narrowed:
                # Before any name is looked up, so a base outside the grant is answered as one that does not exist.
                bases = _given(bases, grant)
                if not bases:
                    return _failed(403, "forbidden", GRANT_GONE if grant.bases else NO_GRANT)
            # Named by id or by name; the whole team's only when asked for explicitly.
            known = {str(b["id"]) for b in bases}
            called: dict[str, list[str]] = {}
            for b in bases:
                called.setdefault(str(b["name"]).lower(), []).append(str(b["id"]))
            if shared := [n for n in named if n not in known and len(called.get(n.lower(), [])) > 1]:
                both = ", ".join(called[shared[0].lower()])
                why = f"Two knowledge bases are named {shared[0]}: name one by its id ({both})."
                return _refused(why)
            by = {i: i for i in known} | {n: ids[0] for n, ids in called.items()}
            unknown = [n for n in named if n not in by and n.lower() not in by]
            missing = f"There is no knowledge base {', '.join(unknown)} to search."
            if unknown and len(unknown) == len(named):
                return _failed(404, "not_found", missing)
            found_names = [n for n in named if n not in unknown]
            ids = list(dict.fromkeys(by.get(n) or by[n.lower()] for n in found_names)) or [str(b["id"]) for b in bases]
            if narrowed:
                ids = [str(b["id"]) for b in bases if str(b["id"]) in ids]
            if not ids:
                return ToolOutcome(True, {"passages": [], "note": "The team has no knowledge bases yet."})
            # No count unless the call gives one: the bases' own retrieval settings decide how many passages return.
            left_ms = max(1, SEARCH_WAIT_MS - int((time.monotonic() - started) * 1000))
            body: Json = {"kbIds": [*ids], "question": query, "deadlineMs": left_ms, **narrowing}
            # Only documents a person verified, when the call asks: kb-service only makes a search stricter with it.
            if arguments.get("verifiedOnly") is not None:
                body["verifiedOnly"] = arguments["verifiedOnly"]
            found = cast(Json, await self.kb.post("/v1/knowledge-bases/search", body, tenant=tenant, team=team))
        except (ServiceCallError, ServiceUnreachable) as e:
            if isinstance(e, ServiceCallError) and e.status in KB_REFUSES:
                return _failed(e.status, e.code, f"The knowledge search was refused: {e}")
            # Said plainly, so the agent says knowledge is unavailable instead of answering as if nothing matched.
            return _failed(503, "unavailable", f"The knowledge bases cannot be reached: {type(e).__name__}.")
        names = {str(b["id"]): str(b["name"]) for b in bases}
        passages = [
            {
                "text": p["text"],
                "title": p["title"],
                "section": p.get("section"),
                "page": p.get("page"),
                # The piece's number and the version it was cited from, so a citation names the piece a person
                # finds on the document's pieces tab, and only while that version is current.
                "pieceNumber": p.get("pieceNumber"),
                "version": p.get("version"),
                "knowledgeBase": names.get(str(p["kbId"]), str(p["kbId"])),
                "itemId": p["itemId"],
            }
            for p in cast(list[Json], found.get("passages") or [])
        ]
        # Whether the passages were reranked, or why not, so a trace of this call says so.
        rerank = {"rerank": found["rerank"]} if found.get("rerank") else {}
        # Each searched base's answer settings by id, which the kernel applies to the answer written from the passages:
        # an uncited answer withheld and replaced by the base's own no-answer message.
        answers = {"answers": found["answers"]} if found.get("answers") else {}
        # A search lane that did not run and why (its model was down), so a trace explains a thin result.
        skipped = cast(list[LaneSkipped], cast(Json, found.get("lanes") or {}).get("skipped") or [])
        lanes = {"skippedLanes": skipped} if skipped else {}
        out = {"passages": passages, "searched": [names[i] for i in ids], **lanes, **rerank, **answers}
        # Told when none of the passages answers the question, or that a part of the search is missing.
        weak = search_note(found.get("noAnswer") is True, skipped, listed=bool(passages))
        said = [*([missing] if unknown else []), *([weak] if weak else [])]
        note = {"note": " ".join(said)} if said else {}
        return ToolOutcome(True, {**out, **note})
