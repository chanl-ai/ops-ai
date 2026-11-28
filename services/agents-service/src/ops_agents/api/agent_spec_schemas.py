"""Request and reply models of the agent spec routes (api/routers/agent_spec.py).

The document travels as a JSON object, not as the `AgentSpec` model: a body that failed the model would answer the
kit's 400 with Pydantic's locations, and the spec routes answer 422 `spec_invalid` with a JSON pointer per problem, so
the document is checked inside the route (ops_agents.domain.agent_spec.parse).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ops_agents.domain.agent_spec import AgentSpec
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


class _SpecViewBase(Out):
    agent_id: str
    version: int
    # SHA-256 of the stored version, the value a save names as `baseDigest` (the same digest GET /v1/agents/{id}
    # answers, so the console's editor and a spec save refuse each other's stale copies).
    digest: str
    status: Literal["draft", "published"]
    can_edit: bool


class SpecView(_SpecViewBase):
    """The spec routes' reply as documented: the document typed by `AgentSpec`, so both SDKs type each part."""

    spec: AgentSpec


class SpecReply(_SpecViewBase):
    """The same reply as the route builds it: the document as stored, not checked again. A version saved before a rule
    was added still reads; validating it on the way out would turn that read into a 500."""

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
