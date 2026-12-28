"""What a run on an agent's thread takes from its caller. The caller sends the message, the knowledge bases to search
(cut to the agent's own), the time zone and, on the shared agent graph, which agent answers. Every other field of the
turn's state (graphs.agent_wrapper.AgentState) is the server's: who asked, which definition answers, what waits for an
approval. The run route, the recovery of a run it started and a run that goes on after a wait take their input here."""

from __future__ import annotations

from typing import Final, cast

from ops_agents.graphs.agent_wrapper import OF_ONE_TURN
from ops_agents.graphs.common import sent_now
from ops_service_kit.errors import Unprocessable
from ops_service_kit.http import Json

from .run_person import CHAT_GRAPH, requester_in_record

CALLERS: Final = ("message", "kb_ids", "time_zone")


def is_agent_graph(graph: str) -> bool:
    return graph == CHAT_GRAPH or graph.startswith("agent:")


def sent_to_agent(row: Json) -> bool:
    """Whether the turns of this thread are sent to an agent by the run route or a schedule. A chat's turn and a
    helper agent's carry fields the server built for them."""
    meta = cast(Json, row.get("meta") or {})
    return is_agent_graph(str(row.get("graph") or "")) and not meta.get("chat") and not meta.get("calledBy")


def _callers(graph: str) -> tuple[str, ...]:
    return ("agent_id", *CALLERS) if graph == CHAT_GRAPH else CALLERS


def check_input(graph: str, given: Json) -> None:
    """A field that is not the caller's is refused by name, never dropped: a caller who sent it expects it to act. A
    value the turn cannot use is refused here too, before the run starts and answers 200."""
    takes = _callers(graph)
    if extra := sorted(set(given) - set(takes)):
        raise Unprocessable(
            f"A run of an agent does not take {', '.join(extra)}. It takes {', '.join(takes)}.",
            code="input_not_accepted",
            details={"fields": extra, "accepted": list(takes)},
        )
    message, bases = given.get("message"), given.get("kb_ids", [])
    wrong = {
        "message": "message is the text to answer" if not isinstance(message, str) or not message.strip() else "",
        "kb_ids": "kb_ids is a list of knowledge base ids"
        if not isinstance(bases, list) or not all(isinstance(b, str) for b in bases)
        else "",
    }
    if said := {field: why for field, why in wrong.items() if why}:
        raise Unprocessable(f"{'; '.join(said.values())}.", code="input_invalid", details={"fields": list(said)})


# A scheduled run starts with an empty transcript, which it keeps when it goes on.
_KEPT: Final = frozenset({"history"})


def as_recorded(row: Json) -> Json:
    """The fields of one turn as a thread of `sent_to_agent` has them, for a turn that goes on after a wait or a
    restart: the live agent answers, and its changes are asked for whoever the thread records."""
    return {**dict.fromkeys(f for f in OF_ONE_TURN if f not in _KEPT), "requested_by": requester_in_record(row)}


# A thread's meta: the writes "Allow for this chat" was answered for on a repeated approval.
TOOLS_ALLOWED: Final = "toolsAllowed"


def turn_input(graph: str, given: Json, *, person: str, sent_at: object = None) -> Json:
    """The graph's input: the caller's fields, and the two the server knows. `person` is who sent the run, empty for a
    key; `sent_at` is the time a recovered run first had, the server's clock when there is none."""
    own = {k: given[k] for k in _callers(graph) if k in given}
    return {**own, "requested_by": person, "sent_at": sent_at if isinstance(sent_at, str) else sent_now()}
