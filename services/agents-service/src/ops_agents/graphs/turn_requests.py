"""The one place the agent service writes a kernel turn's request: a chat reply, one that goes on after an approval, a
workflow's step, an agent test and a draft all say here what sets them apart (`Differences`). Pure: the caller has
resolved the settings and the tools."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ops_agent_kernel.types import (
    AgentSettings,
    ApprovedCall,
    AttachedFile,
    EarlierRun,
    LoopSettings,
    Passage,
    RanCall,
    Resume,
    ToolCallRecord,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
)
from ops_contracts.skill_run import SkillRunState
from ops_service_kit.http import Json


@dataclass(frozen=True)
class TurnIds:
    """The key of every write the turn makes begins with these, so a turn that runs again needs the same two."""

    turn_id: str
    run_id: str


@dataclass(frozen=True)
class Bases:
    """The knowledge bases the turn may search; `all_team` is the agent's option to search every base of its team."""

    kb_ids: Sequence[str] = ()
    all_team: bool = False


@dataclass(frozen=True)
class Differences:
    """What some turns set and others leave as it is: fields of `TurnRequest`, which says what each means."""

    transcript: list[TranscriptMessage] = field(default_factory=list[TranscriptMessage])
    search_text: str | None = None
    attachments: list[AttachedFile] = field(default_factory=list[AttachedFile])
    attached: list[Passage] = field(default_factory=list[Passage])
    knowledge_withdrawn: bool = False
    knowledge_asked: bool | None = None
    resume: Resume | None = None
    approved_calls: list[ApprovedCall] = field(default_factory=list[ApprovedCall])
    ran_calls: list[RanCall] = field(default_factory=list[RanCall])
    carried_skills: list[Json] = field(default_factory=list[Json])
    carried_plan: Json | None = None
    carried_run: SkillRunState | None = None
    handed_to: str | None = None
    earlier_runs: list[EarlierRun] = field(default_factory=list[EarlierRun])
    withheld: list[str] = field(default_factory=list[str])
    output_schema: Json | None = None
    loop: LoopSettings = field(default_factory=LoopSettings)
    asker: str | None = None
    today: str | None = None
    now_line: str | None = None
    check_reply: Callable[[Mapping[str, ToolGrant], Iterable[ToolCallRecord], str], str | None] | None = None


def turn_request(
    *,
    settings: AgentSettings,
    tools: Sequence[ToolGrant],
    ask: str,
    ids: TurnIds,
    bases: Bases,
    differ: Differences,
) -> TurnRequest:
    """A turn's request. One that goes on after a review has no question of its own: its `ask` is not used."""
    return TurnRequest(
        turn_id=ids.turn_id,
        run_id=ids.run_id,
        settings=settings,
        tools=list(tools),
        user_turn=ask if differ.resume is None else None,
        kb_ids=list(bases.kb_ids),
        all_team_knowledge=bases.all_team,
        **vars(differ),
    )
