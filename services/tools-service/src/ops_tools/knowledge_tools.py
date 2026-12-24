"""The built-in Knowledge bases tool: `search_knowledge` answers from the calling team's knowledge bases with
the passages and where each came from, through kb-service's own search, called as the run's tenant and team, so another
team's knowledge base is never searched. A call names its bases (`collections`: an agent's own, which the kernel fills,
or a workflow step's); every base of the team only with `allTeamKnowledgeBases: true`, which the kernel sets for an
agent given that option and a workflow step sets on purpose. A call naming neither is refused. It runs behind
the tool gateway as the platform's local tools do, so grants, the call log and the team's rules apply as to any tool."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, cast

from ops_agent_kernel.ports import ToolOutcome
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import Json

# Every base of the team, asked for explicitly: an agent given the option (the kernel sets it) or a workflow step
# that says so.
ALL_TEAM = "allTeamKnowledgeBases"
NAME_THEM = "Name the knowledge bases to search (collections), or ask for all of the team's (allTeamKnowledgeBases)."
NO_GRANT = "Name the knowledge bases this call may search."
# How long this tool waits for its knowledge. kb-service is told what is left of it, so a rerank ends inside it.
SEARCH_WAIT_MS = 5000


@dataclass(frozen=True)
class KnowledgeGrant:
    """The bases the call's caller was given (ids or names), or every base of its team: set by the service that
    starts the call or by an MCP link's record, never read from the arguments."""

    bases: tuple[str, ...] = ()
    all_team: bool = False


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
            return ToolOutcome(False, {"error": "A knowledge base belongs to a team; this call acts in none."})
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolOutcome(False, {"error": "Say what to search for."})
        started = time.monotonic()
        try:
            bases = cast(list[Json], await self.kb.get("/v1/knowledge-bases/refs", tenant=tenant, team=team))
            named = [str(c).strip() for c in cast(list[Any], arguments.get("collections") or []) if str(c).strip()]
            if not named and arguments.get(ALL_TEAM) is not True:
                # Every caller names its bases (an agent's own, a workflow's step), or asks for the whole team's
                # explicitly; leaving them out never widens a search to every base of the team.
                return ToolOutcome(False, {"error": NAME_THEM})
            # Named by id or by name; the whole team's only when asked for explicitly.
            known = {str(b["id"]) for b in bases}
            called: dict[str, list[str]] = {}
            for b in bases:
                called.setdefault(str(b["name"]).lower(), []).append(str(b["id"]))
            if shared := [n for n in named if n not in known and len(called.get(n.lower(), [])) > 1]:
                both = ", ".join(called[shared[0].lower()])
                why = f"Two knowledge bases are named {shared[0]}: name one by its id ({both})."
                return ToolOutcome(False, {"error": why})
            by = {i: i for i in known} | {n: ids[0] for n, ids in called.items()}
            unknown = [n for n in named if n not in by and n.lower() not in by]
            missing = f"The team has no knowledge base {', '.join(unknown)}."
            if unknown and len(unknown) == len(named):
                return ToolOutcome(False, {"error": missing})
            found_names = [n for n in named if n not in unknown]
            ids = list(dict.fromkeys(by.get(n) or by[n.lower()] for n in found_names)) or [str(b["id"]) for b in bases]
            refused: list[Json] = []
            if grant is not None and not grant.all_team:
                given = {by.get(g) or by.get(g.lower()) for g in grant.bases}
                if not grant.bases:
                    return ToolOutcome(False, {"error": NO_GRANT})
                if named:
                    titles = {str(b["id"]): str(b["name"]) for b in bases}
                    refused = [
                        {"kbId": i, "reason": f"This agent is not given the knowledge base {titles[i]}."}
                        for i in ids
                        if i not in given
                    ]
                order = [by.get(g) or by.get(g.lower()) for g in grant.bases]
                # In the order the agent lists them: that order picks the no-answer message of bases that differ.
                ids = sorted((i for i in ids if i in given), key=order.index)
                if not ids:
                    why = " ".join(str(r["reason"]) for r in refused) or NO_GRANT
                    return ToolOutcome(False, {"error": why, **({"refused": refused} if refused else {})})
            if not ids:
                return ToolOutcome(True, {"passages": [], "note": "The team has no knowledge bases yet."})
            # With no `limit`, the bases' own retrieval settings decide how many passages return.
            left_ms = max(1, SEARCH_WAIT_MS - int((time.monotonic() - started) * 1000))
            body = {"kbIds": ids, "question": query, "deadlineMs": left_ms}
            # The call's own narrowing; kb-service only ever makes a search stricter with it.
            body |= {k: arguments[k] for k in ("limit", "filters", "verifiedOnly") if arguments.get(k) is not None}
            found = cast(Json, await self.kb.post("/v1/knowledge-bases/search", body, tenant=tenant, team=team))
        except (ServiceCallError, ServiceUnreachable) as e:
            # Said plainly, so the agent says knowledge is unavailable instead of answering as if nothing matched.
            return ToolOutcome(False, {"error": f"The knowledge bases cannot be reached: {type(e).__name__}."})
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
        out: dict[str, Any] = {"passages": passages, "searched": [names[i] for i in ids], **rerank}
        if unknown:
            out["note"] = missing
        return ToolOutcome(True, {**out, **({"refused": refused} if refused else {})})
