"""Drafting an agent spec from a description (docs/design/agents-v2/chat-builder.md): one kernel turn whose only tools
search what the person may use, answering a typed draft, then the server's rules on that answer. Nothing is saved.

The rules run on the drafter's answer, never on trust: a part the person accepted comes back as they accepted it, a
part they skipped stays empty, an id the person's searches could not return is removed with a note, and the parts a
security admin owns (hooks, the sandbox's hosts and secrets) and the budget are never drafted.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.types import ToolGrant
from ops_service_kit.http import Json, JsonValue

from ..domain.agent_spec import AgentSpec

SectionName = Literal[
    "basics",
    "instructions",
    "tools",
    "knowledge",
    "skills",
    "helpers",
    "guardrails",
    "output",
    "limits",
    "tests",
    "loop",
    "sandbox",
    "hooks",
]
SECTIONS: tuple[SectionName, ...] = (
    "basics",
    "instructions",
    "tools",
    "knowledge",
    "skills",
    "helpers",
    "guardrails",
    "output",
    "limits",
    "tests",
    "loop",
    "sandbox",
    "hooks",
)
TITLES: dict[SectionName, str] = {
    "basics": "Basics",
    "instructions": "Instructions",
    "tools": "Tools",
    "knowledge": "Knowledge",
    "skills": "Skills",
    "helpers": "Helpers",
    "guardrails": "Guardrails",
    "output": "Output",
    "limits": "Limits",
    "tests": "Tests",
    "loop": "Way of working",
    "sandbox": "Sandbox",
    "hooks": "Hooks",
}
# The spec keys each part owns. `name` and `role` are required by every spec, so Basics is never emptied.
KEYS: dict[SectionName, tuple[str, ...]] = {
    "basics": ("name", "role", "channels", "whenUnsure"),
    "instructions": ("instructions", "brief", "promptMode"),
    "tools": ("toolIds",),
    "knowledge": ("collections", "allTeamKnowledgeBases"),
    "skills": ("skills", "skillMenu"),
    "helpers": ("agents",),
    "guardrails": ("guardrails",),
    "output": ("output",),
    "limits": ("limits",),
    "tests": ("evals",),
    "loop": ("loop",),
    "sandbox": ("sandbox",),
    "hooks": ("hooks",),
}
API_VERSION = "ops.ai/v2"
REPLY_CHARS = 600
# Words in the description that ask for a fixed way of working; without one the draft runs automatically.
LOOP_WORDS = ("plan first", "plan-execute", "supervisor", "swarm", "evaluator", "long-running", "loop")
# A partial draft's reply starts with this, so the person knows to ask again.
PARTIAL = "This draft is partial: drafting stopped at its step or cost limit. Ask again to finish it."

SYSTEM = (
    "You draft an operations agent as an agent spec document (apiVersion ops.ai/v2) from the builder's description. "
    "Search for the tools, knowledge bases, skills, guardrails and helper agents it should use with the find_* tools, "
    "and name only ids a search returned. Answer with JSON: reply (what you drafted, in two or three plain sentences), "
    "spec (the document), and why (one sentence per part you set, keyed by part name: basics, instructions, tools, "
    "knowledge, skills, helpers, guardrails, output, limits, tests, loop). Write at least four eval cases under "
    "evals.cases: a lookup that stays direct (expect.mode [direct]), a change that pauses for approval when a tool "
    "writes (expect.pausesFor approval), a refusal when there is a guardrail (expect.refuses true) and a typical "
    "request. Leave out hooks, the sandbox's hosts and secrets, the budget, and the loop unless the description asks "
    "for a fixed way of working. Set instructions or brief, never both, and give helpers use tool unless the loop is "
    "swarm. Keep every part the builder accepted exactly as given."
)
# The spec's own schema, so a model guessing the shape is asked again by the kernel's answer check instead of handing
# back a draft whose every part needs a fix. Its $defs move to the root, where its "#/$defs/..." references resolve.
_SPEC_SCHEMA: Json = AgentSpec.model_json_schema(by_alias=True)
SCHEMA: Json = {
    "type": "object",
    "required": ["reply", "spec"],
    "properties": {
        "reply": {"type": "string"},
        "spec": {k: v for k, v in _SPEC_SCHEMA.items() if k != "$defs"},
        "why": {"type": "object", "additionalProperties": {"type": "string"}},
    },
    "$defs": _SPEC_SCHEMA.get("$defs", {}),
}
# Named find_*, not search_*: the kernel offers its own `search_tools` on every turn with tools, and a grant of the same
# name is replaced by it.
SEARCHES: dict[str, str] = {
    "find_tools": "tools",
    "find_knowledge": "knowledge",
    "find_skills": "skills",
    "find_guardrails": "guardrails",
    "find_agents": "helpers",
}
SEARCH_SERVER = "builder"


@dataclass(frozen=True)
class Offer:
    """One record the person may use, as a draft's card lists it."""

    id: str
    name: str
    description: str = ""
    access: str | None = None

    def item(self, kind: str) -> Json:
        out: Json = {"id": self.id, "name": self.name, "description": self.description, "kind": kind}
        if self.access is not None:
            out["access"] = self.access
        return out


@dataclass(frozen=True)
class Offers:
    """What the person may use, by part: tools and knowledge where they hold the view cell, skills and guardrails of
    the team, helpers they may chat with. A draft names nothing outside these."""

    tools: Sequence[Offer] = ()
    knowledge: Sequence[Offer] = ()
    skills: Sequence[Offer] = ()
    guardrails: Sequence[Offer] = ()
    helpers: Sequence[Offer] = ()

    def of(self, part: str) -> Sequence[Offer]:
        return cast(Sequence[Offer], getattr(self, part))


def search_grants() -> list[ToolGrant]:
    """The drafter's tools: one read-only search per kind of record, answered in this process (`DrafterTools`)."""
    schema: Json = {"type": "object", "properties": {"query": {"type": "string", "maxLength": 200}}}
    return [
        ToolGrant(
            name, SEARCH_SERVER, f"Search the {part} the builder may use; an empty query lists them.", "read", schema
        )
        for name, part in SEARCHES.items()
    ]


@dataclass
class DrafterTools:
    """The drafter's tool port: each search answers from `offers`, by words in the name or description. It reaches no
    other system, so a draft can change nothing."""

    offers: Offers
    searched: int = 0

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        del key, approval_token
        part = SEARCHES.get(tool)
        if part is None:
            return ToolOutcome(False, {"error": f"{tool} is not a drafting tool."})
        self.searched += 1
        words = str(arguments.get("query") or "").lower().split()
        found = [
            o.item(part)
            for o in self.offers.of(part)
            if all(w in f"{o.id} {o.name} {o.description}".lower() for w in words)
        ][:20]
        return ToolOutcome(True, {"results": cast(JsonValue, found)})


STATE = "\n\n<draft-state>\n"


def drafter_message(
    description: str, message: str | None, draft: Json | None, accepted: list[str], skipped: list[str]
) -> str:
    """The drafter's user turn: the description as the person wrote it, then the follow-up and the current draft with
    the parts to keep, as JSON. The description comes first and unescaped, so a scripted model reads it as typed."""
    state: Json = {
        "message": message,
        "draft": draft,
        "accepted": cast(JsonValue, accepted),
        "skipped": cast(JsonValue, skipped),
    }
    return f"<draft-spec>\n{description}{STATE}{json.dumps(state)}"


def drafter_state(text: str) -> Json:
    """The follow-up and draft a drafter turn carries (drafter_message), for a scripted drafter."""
    return cast(Json, json.loads(text.rsplit(STATE, 1)[1])) if STATE in text else {}


@dataclass
class Part:
    name: SectionName
    patch: Json = field(default_factory=dict[str, JsonValue])
    notes: list[str] = field(default_factory=list[str])
    status: Literal["proposed", "unchanged", "empty", "needs_change"] = "proposed"
    items: list[Json] = field(default_factory=list[Json])


def _ids(value: JsonValue) -> list[str]:
    out: list[str] = []
    for v in cast(list[JsonValue], value) if isinstance(value, list) else []:
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict) and isinstance(v.get("id"), str):
            out.append(cast(str, v["id"]))
    return out


def _kept(value: JsonValue, allowed: set[str]) -> list[JsonValue]:
    """The entries of a list of ids or `{id, ...}` refs whose id is in `allowed`."""
    out: list[JsonValue] = []
    for v in cast(list[JsonValue], value) if isinstance(value, list) else []:
        vid = v if isinstance(v, str) else cast(Json, v).get("id") if isinstance(v, dict) else None
        if isinstance(vid, str) and vid in allowed:
            out.append(v)
    return out


def _not_found(what: str, dropped: list[str]) -> str:
    return f"No matching {what} was found for: {', '.join(dropped)}."


def _filter_ids(part: Part, key: str, what: str, offers: Sequence[Offer], *, skip: str | None = None) -> None:
    value = part.patch.get(key)
    if value is None:
        return
    allowed = {o.id for o in offers} - ({skip} if skip else set())
    kept = _kept(value, allowed)
    dropped = [i for i in _ids(value) if i not in allowed]
    if dropped:
        part.notes.append(_not_found(what, dropped))
    if kept:
        part.patch[key] = kept
    else:
        part.patch.pop(key, None)
    held = set(_ids(kept))
    part.items = [o.item(part.name) for o in offers if o.id in held]


def _guardrails(part: Part, offers: Sequence[Offer]) -> None:
    value = part.patch.get("guardrails")
    if isinstance(value, dict):
        rules = cast(Json, value).get("rules") or []
        allowed = {o.id for o in offers}
        dropped = [i for i in _ids(rules) if i not in allowed]
        if dropped:
            part.notes.append(_not_found("guardrail", dropped))
        part.patch["guardrails"] = {**cast(Json, value), "rules": _kept(rules, allowed)}
        held = set(_ids(_kept(rules, allowed)))
        part.items = [o.item("guardrails") for o in offers if o.id in held]
        return
    _filter_ids(part, "guardrails", "guardrail", offers)


def _has_guardrail(spec: Json) -> bool:
    g = spec.get("guardrails")
    if isinstance(g, dict):
        g = cast(Json, g)
        return bool(g.get("rules") or g.get("blockedTopics"))
    return bool(g)


def _case_kinds(cases: list[Json]) -> set[str]:
    kinds: set[str] = set()
    for c in cases:
        expect = cast(Json, c.get("expect") or {})
        if expect.get("mode") == ["direct"]:
            kinds.add("lookup")
        elif expect.get("pausesFor") == "approval":
            kinds.add("change")
        elif expect.get("refuses") is True:
            kinds.add("refusal")
        else:
            kinds.add("typical")
    return kinds


def _tests(part: Part, spec: Json, writes: bool) -> None:
    evals = cast(Json, part.patch.get("evals") or {})
    cases = [cast(Json, c) for c in cast(list[JsonValue], evals.get("cases") or []) if isinstance(c, dict)]
    wanted = {
        "lookup": "a lookup that stays direct",
        "typical": "a typical request",
        **({"change": "a change that pauses for approval"} if writes else {}),
        **({"refusal": "a refusal"} if _has_guardrail(spec) else {}),
    }
    held = _case_kinds(cases)
    missing = [label for kind, label in wanted.items() if kind not in held]
    if missing:
        part.notes.append(f"Not drafted: {', '.join(missing)}.")


def _wants_loop(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in LOOP_WORDS)


def apply_rules(
    proposed: Json,
    *,
    base: Json,
    accepted: Sequence[str],
    skipped: Sequence[str],
    offers: Offers,
    agent_id: str | None,
    asked: str,
    why: Mapping[str, str],
) -> tuple[Json, list[Part]]:
    """The spec to return and one `Part` per section, in order. `base` is the current draft (empty on a first draft),
    `asked` the description and follow-up together."""
    parts: list[Part] = []
    spec: Json = {"apiVersion": API_VERSION}
    write_tools = {o.id for o in offers.tools if o.access not in (None, "read", "workflow")}
    for name in SECTIONS:
        keys = KEYS[name]
        part = Part(name)
        if name in accepted:
            part.patch = {k: base[k] for k in keys if k in base}
            part.status = "unchanged"
        elif name in skipped and name != "basics":
            part.status = "empty"
            part.notes.append("Skipped; it is not drafted again.")
        else:
            part.patch = {k: proposed[k] for k in keys if k in proposed}
            if name == "basics":
                for k in ("name", "role"):
                    if k not in part.patch and k in base:
                        part.patch[k] = base[k]
            elif name == "tools":
                _filter_ids(part, "toolIds", "tool", offers.tools)
            elif name == "knowledge":
                _filter_ids(part, "collections", "knowledge base", offers.knowledge)
            elif name == "skills":
                _filter_ids(part, "skills", "skill", offers.skills)
            elif name == "helpers":
                _filter_ids(part, "agents", "agent you may chat with", offers.helpers, skip=agent_id)
            elif name == "guardrails":
                _guardrails(part, offers.guardrails)
            elif name == "limits" and isinstance(limits := part.patch.get("limits"), dict):
                held = {k: v for k, v in cast(Json, limits).items() if k != "budget"}
                if "budget" in limits:
                    part.notes.append("The budget is set by the platform default, not by a draft.")
                if held:
                    part.patch["limits"] = held
                else:
                    part.patch.pop("limits", None)
            elif name == "loop" and part.patch and not _wants_loop(asked):
                part.patch = {}
                part.notes.append("Automatic by default; ask for a fixed way of working to set one.")
            elif name == "sandbox" and isinstance(box := part.patch.get("sandbox"), dict):
                box = cast(Json, box)
                if box.get("network") or box.get("secrets"):
                    part.notes.append("Add hosts and secrets on the Sandbox tab.")
                part.patch["sandbox"] = {k: v for k, v in box.items() if k not in ("network", "secrets")}
            elif name == "hooks":
                part.patch = {}
                part.notes.append("Set by a security admin.")
            if not part.patch:
                part.status = "empty"
        if part.status != "empty" and why.get(name):
            part.notes.insert(0, why[name])
        spec |= part.patch
        parts.append(part)
    tests = next(p for p in parts if p.name == "tests")
    if tests.status != "empty":
        writes = any(t in write_tools for t in _ids(spec.get("toolIds")))
        _tests(tests, spec, writes)
    return spec, parts


def problem_part(path: str) -> SectionName:
    """The part a problem's JSON pointer falls in; anything outside a part's keys belongs to Basics."""
    top = path.strip("/").split("/", 1)[0]
    for name, keys in KEYS.items():
        if top in keys:
            return name
    return "basics"
