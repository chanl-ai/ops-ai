"""Request and reply models of the agent spec routes (api/routers/agent_spec.py).

The document travels as a JSON object, not as the `AgentSpec` model: a body that failed the model would answer the
kit's 400 with Pydantic's locations, and the spec routes answer 422 `spec_invalid` with a JSON pointer per problem, so
the document is checked inside the route (ops_agents.domain.agent_spec.parse).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ops_service_kit.http import In, JsonValue, Out

Document = dict[str, JsonValue]


class SpecSave(In):
    spec: Document
    # Both required when the agent exists: a save made from an older copy is refused (409 `stale_base`).
    base_version: int | None = None
    base_digest: str | None = None
    note: str | None = Field(default=None, max_length=2000)


class SpecIn(In):
    spec: Document


class SpecDiffIn(In):
    spec: Document
    against: Literal["draft", "live"] = "draft"


class SpecProblem(Out):
    path: str
    code: str
    message: str


class SpecSummary(Out):
    loop_kind: str
    tools: int
    helpers: int
    eval_cases: int


class SpecCheck(Out):
    ok: bool
    problems: list[SpecProblem]
    summary: SpecSummary | None = None


class SpecView(Out):
    """The spec routes' reply: the document as stored, not checked again, so a version saved before a rule was added
    still reads. Its shape is the `AgentSpec` component the document declares (app.py, declare_documents)."""

    agent_id: str
    version: int
    # SHA-256 of the stored version, the value a save names as `baseDigest` (the same digest GET /v1/agents/{id}
    # answers, so the console's editor and a spec save refuse each other's stale copies).
    digest: str
    status: Literal["draft", "published"]
    can_edit: bool
    spec: Document


class SpecChange(Out):
    op: Literal["add", "remove", "replace"]
    path: str
    before: JsonValue = None
    after: JsonValue = None


class SpecDiff(Out):
    against: Literal["draft", "live"]
    version: int
    changes: list[SpecChange]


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


class SpecDraftIn(In):
    description: str = Field(min_length=1, max_length=8000)
    # The current draft, when revising: the parts in `accepted` come back from it unchanged.
    draft: Document | None = None
    accepted: list[SectionName] = Field(default_factory=list[SectionName])
    # Parts the person skipped: returned empty in this and every later draft that names them.
    skipped: list[SectionName] = Field(default_factory=list[SectionName])
    message: str | None = Field(default=None, max_length=4000)
    # Set when drafting changes to an existing agent: the caller must be able to edit it.
    agent_id: str | None = Field(default=None, max_length=80)


class DraftItem(Out):
    id: str
    name: str
    description: str = ""
    kind: str
    access: str | None = None


class DraftSection(Out):
    name: SectionName
    title: str
    status: Literal["proposed", "unchanged", "empty", "needs_change"]
    # One or two sentences shown under the part: why it was drafted, and any note on what was left out.
    why: str
    patch: Document
    items: list[DraftItem]
    problems: list[SpecProblem]


class DraftUsage(Out):
    calls: int
    cost_usd: str
    # The drafter stopped at its step or cost limit, so some parts may be missing.
    partial: bool
    stop_reason: str


class SpecDraft(Out):
    spec: Document
    sections: list[DraftSection]
    reply: str = Field(max_length=600)
    usage: DraftUsage


class SpecTryIn(In):
    spec: Document
    say: str = Field(min_length=1, max_length=8000)


class SpecTryOut(Out):
    """One test turn of an unsaved spec. No thread is kept: `events` is the turn as it ran, ending with the reply."""

    events: list[Document]
    reply: str
    modes: list[str]
    # Where a live turn would wait for a person: the gate, its reviewers and the tool.
    would_pause: Document | None = None
    # The agent the turn handed the conversation to, and the message; the target runs no turn here.
    handoff: Document | None = None


class HelperView(Out):
    """One agent this agent may ask (`tool`) or hand the conversation to (`handoff`), from the spec's agents part.
    A helper in a team where the caller lacks View on Agents is `hidden`: its team is named so the console can say
    whom to ask, and its name and role are left out."""

    id: str
    use: Literal["tool", "handoff"]
    # The version the spec pins; absent means the helper's live version.
    version: int | None = None
    hidden: bool = False
    team_id: str | None = None
    name: str | None = None
    role: str | None = None
    live_version: int | None = None
    # The spec names an agent the tenant no longer has.
    missing: bool = False
