"""Chat contract, mirroring apps/console/src/lib/types/chat.ts field for field.

Hand-written until `make contracts` generates it from packages/contracts (spec 17 section 4). Fields are snake_case in
Python and camelCase on the wire; every model dumps with `wire()` so the console reads exactly the TypeScript shape.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, model_validator

from .pieces import ItemKind
from .skill_run import SkillRunState
from .wire import ReplyShape, ServiceShape, WireModel


class Citation(ReplyShape):
    n: int
    document_id: str
    title: str
    section: str
    page: int | None = None
    # The piece's number as the document's pieces tab shows it; absent for an attached file and older messages.
    piece_number: int | None = None
    version: str
    snippet: str
    # Set when the passage is from a file attached in the conversation: the citation opens it in Files.
    file_id: str | None = None
    url: str | None = None
    precedence_note: str | None = None
    stale: bool | None = None
    verified: bool | None = None
    review_overdue: bool | None = None
    connection_revoked: bool | None = None
    in_force_on: str | None = None
    superseded_today: bool | None = None
    # Whether the reader may open the cited knowledge document (search's check, knowledge.view in their team); false
    # hides Open document from a chat user, whom the document route refuses. Unset on a file's citation.
    may_open_document: bool | None = None


class KbRef(ReplyShape):
    id: str
    name: str


class ChatAgent(ReplyShape):
    id: str
    name: str
    role: str
    version: int
    model: str
    default_kb_ids: list[str]
    suggestions: list[str]
    # Knowledge bases this agent may search, with display names; a thread may narrow these, never widen (07 CD-8).
    kbs: list[KbRef] | None = None


# ── Widgets ──


class WidgetBase(ReplyShape):
    id: str
    title: str
    app: str
    tool: str
    as_of: str
    # The tool's action in words, as people read it; `tool` stays for builders and the event log.
    tool_label: str = ""


class TableColumn(ReplyShape):
    key: str
    label: str
    align: Literal["left", "right"] | None = None
    tone: bool | None = None


class TableWidget(WidgetBase):
    kind: Literal["table"] = "table"
    columns: list[TableColumn]
    rows: list[dict[str, str | int | float]]
    href: str | None = None


class ChartSeries(ReplyShape):
    key: str
    label: str


class ChartWidget(WidgetBase):
    kind: Literal["chart"] = "chart"
    chart: Literal["bar", "line"]
    x_key: str
    y_label: str | None = None
    series: list[ChartSeries]
    data: list[dict[str, str | int | float]]


class LabelValue(ReplyShape):
    label: str
    value: str


class RecordWidget(WidgetBase):
    kind: Literal["record"] = "record"
    subtitle: str | None = None
    status: str | None = None
    fields: list[LabelValue]
    href: str | None = None


ApprovalState = Literal["pending", "awaiting_second", "approved", "rejected"]
Risk = Literal["critical", "high", "medium", "low"]


class ApprovalWidget(WidgetBase):
    kind: Literal["approval"] = "approval"
    review_id: str
    action: str
    summary: str
    fields: list[LabelValue]
    risk: Risk
    consequence: str | None = None
    # The operation or the workspace is set to ask, so the console gets a step-up before sending the approval.
    step_up: bool | None = None
    state: ApprovalState
    decided_by: str | None = None
    reason: str | None = None
    # Whom the thread waits on while the approval is open: the operation's reviewers, or a second approver.
    waiting_on: str | None = None
    # Whether the person reading the thread may decide it now, by the decision route's checks.
    can_decide: bool | None = None
    # The app asks before changes: the person who asked answers it themselves, with Allow, Deny and Allow for this
    # chat, instead of a reviewer approving it.
    ask_first: bool | None = None
    # What a decision on this card names it by (`approvalId` on the decision routes).
    approval_id: str | None = None


class FormWidgetField(ReplyShape):
    key: str
    label: str
    type: Literal["text", "textarea", "number", "date", "select", "multi", "boolean"]
    options: list[str] | None = None
    value: str | None = None
    required: bool | None = None


class FormWidget(WidgetBase):
    kind: Literal["form"] = "form"
    description: str
    fields: list[FormWidgetField]
    submit_label: str
    state: Literal["open", "submitted"]
    values: dict[str, str] | None = None
    result: str | None = None


class Metric(ReplyShape):
    label: str
    value: str
    delta: str | None = None
    tone: Literal["good", "bad", "neutral"] | None = None


class MetricWidget(WidgetBase):
    kind: Literal["metric"] = "metric"
    metrics: list[Metric]


ChatWidget = Annotated[
    TableWidget | ChartWidget | RecordWidget | ApprovalWidget | FormWidget | MetricWidget,
    Field(discriminator="kind"),
]


class ApproveAction(WireModel):
    type: Literal["approve"]
    step_up_token: str | None = None
    # "Allow for this chat" on an app that asks before changes.
    for_chat: bool | None = None
    # The step the caller's card stands for; the card's own when left out.
    approval_id: str | None = None


class RejectAction(WireModel):
    type: Literal["reject"]
    reason: str
    approval_id: str | None = None


class SubmitAction(WireModel):
    type: Literal["submit"]
    values: dict[str, str]


WidgetAction = Annotated[ApproveAction | RejectAction | SubmitAction, Field(discriminator="type")]

# ── Messages ──


class WidgetHint(ReplyShape):
    # A renderer id the console uses when it can draw the shape (table, line, bar, area, fields, stat, ...).
    prefer: str | None = None
    title: str | None = None
    x: str | None = None
    y: list[str] | None = None
    # Rows the tool returned when the part holds fewer (the shaper keeps MAX_ROWS), so the console can say so.
    truncated_from: int | None = None


class WidgetTemplateRef(ReplyShape):
    """The published widget template a layout part was filled from."""

    id: str
    version: int
    name: str


class WidgetPart(ReplyShape):
    """A shaped result ("Widget architecture"): a shape and its data, never a tool or component name; the
    console's widget registry picks how to draw it. Matches apps/console/src/lib/types/widgets.ts.

    Or a layout: a tree of catalogue primitives the kernel checked (ops_agent_kernel.layout), filled from an
    agent's widget template (`template` names it) or composed by the model. Exactly one of `shape` and `layout`."""

    type: Literal["widget"] = "widget"
    id: str
    shape: Literal["rows", "series", "record", "metric", "form", "decision", "steps"] | None = None
    data: JsonValue = None
    hint: WidgetHint | None = None
    # JSON Schema for a `form` part's fields (lib/types/widgets.ts).
    schema_: JsonValue = Field(default=None, alias="schema")
    layout: dict[str, JsonValue] | None = None
    template: WidgetTemplateRef | None = None
    # The generic kind the layout is (ops_agent_kernel.kinds) when the agent showed one with `present {kind}`.
    kind: str | None = None

    @model_validator(mode="after")
    def _one_form(self) -> WidgetPart:
        if (self.shape is None) == (self.layout is None):
            raise ValueError("a widget part has exactly one of shape and layout")
        return self


class ToolGate(ReplyShape):
    gate: str
    reviewers: str


class SignedIn(ReplyShape):
    """Whose login of an app a call ran as: the team's or the person's own, the login's name and the app's account."""

    whose: Literal["team", "person"]
    login: str
    app: str


class ToolCall(ReplyShape):
    id: str
    name: str
    # The call's action in words ("Look up accounts"), as review_text.call_label words it; people read this, not `name`.
    label: str | None = None
    server: str
    input: dict[str, JsonValue]
    output: JsonValue = None
    # waiting: held for an approval (`gated` names the reviewers, or the person answers an ask-first card) and not run.
    status: Literal["running", "waiting", "success", "failed"]
    duration_ms: int
    gated: ToolGate | None = None
    # Set on a call an app's login signed: the chat card says who acted in the app and that the person asked.
    signed_in: SignedIn | None = None
    # Set on a write of the Files app's own documents, whatever the team has named its copy of the app; never on a
    # team's own tool of the same name.
    writes_document: bool | None = None


class MessageFeedback(ReplyShape):
    rating: Literal["up", "down"]
    reason: str | None = None


class QuestionChoice(ReplyShape):
    id: str
    document_id: str
    piece_id: str | None = None
    label: str
    # "gone": what the choice named is no longer there, so it cannot be taken.
    unavailable: Literal["gone"] | None = None


class QuestionReply(ReplyShape):
    """What answered a question: the choice taken, or the words typed. One of the two is null."""

    choice_id: str | None = None
    text: str | None = None

    @model_validator(mode="after")
    def _one_of_them(self) -> QuestionReply:
        if (self.choice_id is None) == (self.text is None):
            raise ValueError("give a choiceId or a text, one of the two")
        return self


class DocumentQuestion(ReplyShape):
    id: str
    text: str
    choices: list[QuestionChoice]
    # Null until it is answered.
    answer: QuestionReply | None = None


class ChatAttachment(ReplyShape):
    file_id: str
    name: str
    size: int


class LoadedSkill(ReplyShape):
    skill_id: str
    name: str
    version: int
    # The words that matched its use-when line; "Always on" for always-on skills.
    matched: str
    # The part of a skill with parts that ran, by its slug; absent for a whole skill.
    part: str | None = None
    # How it entered the reply: picked from the / menu, carried from the reply before, loaded by the model on a
    # match, or always on. Absent on replies written before picks existed.
    # started: a skill with steps began running; it is never carried as text, the running-skill record carries it.
    how: Literal["picked", "carried", "loaded", "always", "started"] | None = None
    # The inputs a picked part was filled with, kept so the next reply carries the same text.
    inputs: dict[str, str] | None = None


class BudgetPause(ReplyShape):
    """A turn paused on the conversation's budget. The numbers are the thread's ledger at the pause, from
    agents-service's meter, never a sum the client made."""

    # The pause's interrupt id; an answer names it, so a tab showing an older pause is refused.
    id: str | None = None
    # Which cap was reached: calls, tokens or cost.
    limit: Literal["calls", "tokens", "cost"]
    spent: str
    cap: str
    state: Literal["waiting", "continued", "raised"] = "waiting"
    # Who continued or raised it, and the caps it went on with.
    answered_by: str | None = None
    new_cap: str | None = None


class BudgetAnswer(WireModel):
    """Continue adds one more allotment of what the conversation started with (its owner); raise sets new caps for
    this conversation (an admin of its team)."""

    action: Literal["continue", "raise"]
    # The pause this answers (BudgetPause.id); when given and the conversation now waits on another, 409 stale_pause.
    pause_id: str | None = None
    max_calls: int | None = Field(default=None, ge=1)
    max_cost: Decimal | None = Field(default=None, gt=0)


class GuardrailHit(ReplyShape):
    guardrail_id: str
    version: int
    name: str
    topic: str
    # before: refused unanswered; after: the answer was replaced by the message; corrected: rewritten once without it.
    when: Literal["before", "after", "corrected"]


class GuardrailAudit(ReplyShape):
    """Text a guardrail kept from the person (withheld: never shown) or took back after it was shown (retracted),
    with the rule and when. Only a reader allowed to view the audit gets it; the stream never carries it."""

    kind: Literal["withheld", "retracted"]
    text: str
    guardrail: GuardrailHit | None = None
    stop_reason: str | None = None
    at: str | None = None


class ChatOverrides(ReplyShape):
    """What a caller asks for on a thread or one message, checked against the agent's limits by the resolver
    (agents-service activities/overrides.py); unknown fields are refused."""

    model: str | None = None
    temperature: float | None = None
    # Added after the agent's instructions; never replaces them.
    instructions: str | None = None
    # Granted tools switched off; a caller never adds one.
    tools_off: list[str] | None = None
    knowledge_base_ids: list[str] | None = None
    budget_usd: float | None = None
    output_schema: dict[str, JsonValue] | None = None
    variables: dict[str, JsonValue] | None = None
    # Widgets narrow only: switch pinned ones off, switch composing off, lower the per-answer cap.
    widgets_off: list[str] | None = None
    compose_off: bool | None = None
    widgets_per_turn: int | None = None
    # The account each app's calls use in this chat, app id to account name, as the person picked it in the
    # composer's connectors; over the agent's own. Tools-service checks each (a person's own account only for them).
    accounts: dict[str, str] | None = None


class StepUsage(ServiceShape):
    """What a run, a reply, a test turn or a trace step spent, one shape for all of them: model calls and tokens from
    the model call records. Cost is set where the gateway's call log prices it (a reply, a thread, a run), seconds on
    a reply from its run starting to finishing, model on a test turn as the alias it ran on.
    `unreported` counts the calls sent that came back with no token count, and is left out when there are none."""

    # A sender leaves out what it does not measure, so only the three counts are listed as required.
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)

    calls: int
    input_tokens: int
    output_tokens: int
    # The part of input_tokens the provider read from its prompt cache. None where the count is not known (a
    # conversation's total, a step whose provider reported none); 0 says the provider read nothing from its cache.
    cached_input_tokens: int | None = None
    # An amount in the workspace currency, as a string so no float rounds it: six decimal places where the call log's
    # own sum is sent, two on a reply and its trace.
    cost: str | None = None
    seconds: float | None = None
    model: str | None = None
    # With it, the tokens are a part of what was spent.
    unreported: int | None = Field(default=None, exclude_if=lambda v: v is None)


class EffectiveSettings(ReplyShape):
    """The settings a turn ran on and where each came from ("agent", "thread" or "turn"); recorded on every turn as
    `run.settings` and kept with the assistant message."""

    model: str
    temperature: float | None = None
    added_instructions: list[str] = Field(default_factory=list[str])
    tools_off: list[str] = Field(default_factory=list[str])
    knowledge_base_ids: list[str]
    budget_usd: float | None = None
    output_schema: dict[str, JsonValue] | None = None
    variables: dict[str, JsonValue] | None = None
    widgets_off: list[str] = Field(default_factory=list[str])
    compose_off: bool = False
    widgets_per_turn: int | None = None
    sources: dict[str, str] = Field(default_factory=dict[str, str])


class NamedRef(ReplyShape):
    id: str
    name: str


class ThreadLimits(ReplyShape):
    """What the agent lets a banker change on this thread, joined with names, so the settings panel offers only what
    the server would accept."""

    allowed_models: list[str]
    default_model: str
    temperature_min: float | None = None
    temperature_max: float | None = None
    knowledge_bases: list[NamedRef]
    switchable_tools: list[NamedRef]
    may_add_instructions: bool
    budget_ceiling_usd: float | None = None
    switchable_widgets: list[NamedRef] = Field(default_factory=list[NamedRef])
    may_compose: bool = False
    widgets_per_turn: int | None = None


class ThreadSettings(ReplyShape):
    limits: ThreadLimits
    overrides: ChatOverrides | None = None
    effective: EffectiveSettings


class RememberedItem(ReplyShape):
    """One memory a reply saved, confirmed or asked about; an episode has no key. The thread keeps only
    the id, kind, status and decision, so a reload reads key and value from the memory, and a forgotten one has
    neither."""

    id: str
    kind: Literal["preference", "procedure", "fact", "person", "case", "episode"]
    key: str | None = None
    value: str | None = None
    # The memory's status now: active, suggested (waits for a yes), conflict (waits for a choice), superseded or
    # forgotten.
    status: Literal["active", "suggested", "conflict", "superseded", "forgotten"] | None = None
    # What learning did: new, same (confirmed one already kept), replaces or conflicts.
    decision: Literal["new", "same", "replaces", "conflicts"] | None = None


class ChatMessage(ReplyShape):
    id: str
    role: Literal["user", "assistant"]
    content: str
    at: str
    attachments: list[ChatAttachment] | None = None
    citations: list[Citation] | None = None
    # RetrievalTrace is owned by the knowledge service; the Runtime has no retrieval trace to send yet.
    trace: dict[str, JsonValue] | None = None
    tool_calls: list[ToolCall] | None = None
    widgets: list[ChatWidget] | None = None
    # Shaped tool results, drawn by the console's widget registry; kept with the message so a reload shows them.
    parts: list[WidgetPart] | None = None
    feedback: MessageFeedback | None = None
    no_answer: bool | None = None
    # The person chose a part of a document for the message this replies to, and that document is at the same revision
    # after the reply as when the message was sent; absent otherwise, and when it could not be read. For the screen to
    # say so: it is never sent to the model.
    document_unchanged: bool | None = None
    # Why, when known: an edit was refused for reaching outside the chosen part, or the part was removed by someone
    # else while the reply was made.
    document_unchanged_reason: Literal["outside_choice", "chosen_part_gone"] | None = None
    # Some document holds a change this reply saved; absent otherwise.
    document_changed: bool | None = None
    # The "which one?" question this reply ended with.
    question: DocumentQuestion | None = None
    # Which model answered, e.g. a fallback when the primary provider refused (not yet in chat.ts).
    model: str | None = None
    stopped: bool | None = None
    error: str | None = None
    # Why, when the model endpoint refused the reply (rate_limited, key_budget_exhausted, ...); kept with the message
    # so a reload shows the same plain text the live stream did.
    error_code: str | None = None
    # The pinned guardrail that refused the question or replaced the answer; the content is then its message.
    guardrail: GuardrailHit | None = None
    # What the guardrail kept back or took back, for an auditor only (GuardrailAudit).
    guardrail_audit: list[GuardrailAudit] | None = None
    # Skills the turn loaded, always-on first; the turn's detail reads "Loaded skill X v1".
    skills: list[LoadedSkill] | None = None
    # The settings the turn ran on; absent on turns from before overrides.
    settings: EffectiveSettings | None = None
    # What the reply spent; absent when no model call was recorded for it.
    usage: StepUsage | None = None
    # The conversation's budget ran out during this turn; the turn waits until it is continued or raised.
    budget: BudgetPause | None = None
    # The agent that wrote this reply: after a handover it is not the agent the conversation started on.
    agent_id: str | None = None
    agent_name: str | None = None
    # What this turn saved about the person, so the reply can say so; absent when it saved nothing.
    remembered: list[RememberedItem] | None = None
    # Up to three next asks the turn offers as chips, filled from its data (an open record, a field's picklist); a click
    # sends one as the person's next message.
    follow_ups: list[Annotated[str, Field(min_length=1, max_length=120)]] | None = Field(default=None, max_length=3)
    # The skill running step by step after this reply, and the newest that ended; absent when the turn had none.
    # The next reply goes on from it.
    skill_run: SkillRunState | None = None
    # How the turn worked (mode, plan, helpers, hand-overs); absent on a reply that streamed none of them.
    turn: TurnBlocks | None = None
    # The run that wrote this reply, for its trace; absent on a message no run wrote.
    run_id: str | None = None
    # The turn the reply's saves are recorded under, for the turns routes: the run's own id, or for a retry or a
    # resumed run the id of the run that was first asked.
    turn_id: str | None = None
    # Retry may run this reply again from the call that failed: it is the latest reply, it failed on a retryable
    # error, and its run stored a question. Decided by the service, so the console never repeats the rule.
    can_retry: bool = False
    # True on the reply whose run is still being written; a finished reply never carries it. A reply whose process
    # died also reads true until its chat is taken over or the sweeper ends it. A reader follows
    # the run's frames by `run_id`. A stream that closes with neither chat.done nor chat.error says nothing about the
    # reply (a run continued after its process died writes no frames under this id): read the thread again.
    running: bool | None = None
    # True on the running reply a stop was already asked for, so a page opened after the stop shows it as stopping
    # instead of offering Stop again.
    stopping: bool | None = None


class ChatThreadBase(ReplyShape):
    id: str
    title: str
    agent_id: str
    agent_name: str
    agent_version: int
    kb_ids: list[str]
    kb_names: list[str]
    pinned: bool
    archived: bool
    owner: str
    created_at: str
    last_message_at: str
    message_count: int
    # Set while the conversation is handed over: the agent it started on, which Back returns to.
    start_agent_id: str | None = None
    start_agent_name: str | None = None
    # A builder's test of the agent, set by the server only: left out of counts and memory, listed under Test.
    test: bool = False


class ChatThread(ChatThreadBase):
    messages: list[ChatMessage]
    # The documents the chat is about, the first it met first: the order the agent numbers them in.
    document_ids: list[str] | None = None
    # A chat that used a document is read by its owner only, so no sharing is offered.
    private: bool | None = None


class ChatThreadRow(ChatThreadBase):
    preview: str
    widgets: int
    citations: int


class ChatThreadInput(WireModel):
    # Left out, the conversation starts on the team's default agent.
    agent_id: str | None = None
    kb_ids: list[str]
    title: str | None = None
    # Apply to every message in the thread. Raw, so agents-service's overrides.parse refuses an unknown or mistyped
    # field with 422 naming it, like a value outside the limits.
    overrides: dict[str, JsonValue] | None = None
    attachments: list[ChatAttachment] | None = None
    # Ask to test the agent: each message runs its newest version, draft included. Granted only to a caller
    # who may test the agent; the mark is stored by the server and never changes after.
    test: bool = False
    # With `test`, the saved version every message runs instead of the newest: a compare asks the same question
    # of two versions on two test threads.
    test_version: int | None = Field(default=None, ge=1)


class ChatThreadPatch(WireModel):
    title: str | None = None
    pinned: bool | None = None
    archived: bool | None = None
    kb_ids: list[str] | None = None
    # Hands the conversation to this agent (an @mention); the agent it started on hands it back.
    agent_id: str | None = None


class TeamDefaultAgent(ReplyShape):
    # None until provisioning or a team admin sets one.
    agent_id: str | None
    agent_name: str | None = None
    # Whether the caller may change it (team.manage in their team), so the console offers the control only then.
    can_change: bool = False


class TeamDefaultAgentInput(WireModel):
    agent_id: str


class BulkThreadPatch(WireModel):
    pinned: bool | None = None
    archived: bool | None = None


class BulkUpdateInput(WireModel):
    ids: list[str]
    patch: BulkThreadPatch


class BulkDeleteInput(WireModel):
    ids: list[str]


class BulkSkip(ReplyShape):
    id: str
    reason: str


class BulkResult(ReplyShape):
    updated: list[str]
    skipped: list[BulkSkip]


class SkillPick(WireModel):
    """A skill picked from the / menu for this one reply: a published skill of the team, one of its parts when it has
    parts, and the values of its inputs."""

    skill_id: str = Field(min_length=1, max_length=120)
    part: str | None = Field(default=None, max_length=64)
    inputs: dict[str, str] = Field(default_factory=dict[str, str], max_length=20)


class DocumentSelection(WireModel):
    """The part of the open document a message is about: the pieces it touches, with the words when only some of a
    piece's are chosen, or the piece to add something after. Text that is not an id names nothing."""

    pieces: list[str] = Field(default_factory=list[str], max_length=200)
    words: str | None = Field(default=None, max_length=4000)
    after: str | None = None
    # The revision the choice was made on.
    revision: int | None = Field(default=None, ge=1)


class QuestionAnswer(WireModel):
    """The reply to a "which one?" question: the choice pressed, or words typed instead."""

    question_id: str = Field(min_length=1, max_length=120)
    choice_id: str | None = Field(default=None, max_length=120)
    text: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _one_of_them(self) -> QuestionAnswer:
        if (self.choice_id is None) == (self.text is None):
            raise ValueError("give a choiceId or a text, one of the two")
        return self


class SendInput(WireModel):
    content: str
    # A skill picked for this reply; needs skills: view in the team.
    skill: SkillPick | None = None
    attachments: list[ChatAttachment] | None = None
    # This message only; may narrow the thread's overrides. Raw, checked by overrides.parse (see ChatThreadInput).
    overrides: dict[str, JsonValue] | None = None
    regenerate: str | None = None
    edit: str | None = None
    # The person's time zone (America/Toronto), for the date the agent is told. One that is not a time zone is
    # read as none given, and the date is in UTC.
    time_zone: str | None = None
    # The Library document open beside the chat, which "this document" means. The agent reads it as the person, so
    # one they may not see stays unread; text that is not an id is read as none given.
    open_document: str | None = None
    # The part of that document the message is about; nothing without `open_document`.
    selection: DocumentSelection | None = None
    # The answer to a question the reply before asked: the choice pressed or the words typed. It is taken once, and only
    # from the person who was asked.
    answer: QuestionAnswer | None = None


class FeedbackInput(WireModel):
    feedback: MessageFeedback | None


class PaginationMeta(ReplyShape):
    page: int
    page_size: int
    total: int
    total_pages: int
    has_next: bool
    has_prev: bool


class ThreadList(ReplyShape):
    """`ListResult<ChatThreadRow>`: rows, pagination and per-key facet counts."""

    data: list[ChatThreadRow]
    pagination: PaginationMeta
    facets: dict[str, dict[str, int]]
    # Set when the list was read by `cursor` and more rows follow; pass it back as `cursor` for the next page.
    next_cursor: str | None = None


# ── Stream events ──

StatusPhase = Literal["thinking", "retrieving", "calling_tool", "writing", "checking"]


class StartEvent(WireModel):
    type: Literal["start"] = "start"
    user_message: ChatMessage | None = None
    message_id: str
    # The run this reply is, which `POST /v1/threads/{thread}/runs/{run}/cancel` stops.
    run_id: str | None = None


class StatusEvent(WireModel):
    type: Literal["status"] = "status"
    phase: StatusPhase


class ToolStartEvent(WireModel):
    type: Literal["tool_start"] = "tool_start"
    call: ToolCall


class ToolEndEvent(WireModel):
    type: Literal["tool_end"] = "tool_end"
    call: ToolCall


class WidgetEvent(WireModel):
    type: Literal["widget"] = "widget"
    widget: ChatWidget


class PartEvent(WireModel):
    """A shaped tool result, after the tool_end it came from."""

    type: Literal["part"] = "part"
    part: WidgetPart


class TextEvent(WireModel):
    type: Literal["text"] = "text"
    delta: str


class ReplaceEvent(WireModel):
    """The answer streamed so far is replaced by `text`: a guarded answer its after-answer check corrected or refused,
    or cleared when the turn ended before the check ran. What was shown before it is kept on the record as a
    `retracted` GuardrailAudit, for a reader allowed to view the audit
    (docs/services/agents-service/chat-streaming.md)."""

    type: Literal["replace"] = "replace"
    text: str


class CitationsEvent(WireModel):
    type: Literal["citations"] = "citations"
    citations: list[Citation]


ModeName = Literal["direct", "plan", "helpers", "sandbox"]


class ModeStep(ServiceShape):
    """One way of working a turn used, named at its first use (docs/design/agents-v2/automatic-mode-and-loop-kinds.md).
    `fixed` when the builder set the loop kind. The same shape is the chat's `mode` event, the thread stream's mode
    frame and a trace's mode step, so it is declared once."""

    type: Literal["mode"] = "mode"
    mode: ModeName
    reason: str
    fixed: bool
    at_step: int = 0


# The turn used a way of working for the first time: answered directly, planned, asked a helper or opened the workspace.
ModeEvent = ModeStep


class PlanStepOut(ReplyShape):
    id: str
    text: str
    status: Literal["pending", "doing", "done", "skipped"]
    note: str | None = None


class PlanEvent(WireModel):
    """The turn's plan, sent whole each time it changes; `revision` counts the replans."""

    type: Literal["plan"] = "plan"
    title: str
    steps: list[PlanStepOut]
    revision: int


class AgentAskedEvent(WireModel):
    """A helper agent was asked a question on this turn (`started`), then answered it (`finished`)."""

    type: Literal["agent_asked"] = "agent_asked"
    agent_id: str
    agent_name: str
    question: str
    status: Literal["started", "finished"]
    summary: str | None = None
    call_id: str
    # The helper's own thread and run, for the link to its steps: set only when the reader may open them (the trace
    # route answers for the same reader). Otherwise `steps_hidden`, with the helper's team the reason names.
    thread_id: str | None = None
    run_id: str | None = None
    steps_hidden: bool | None = None
    team_id: str | None = None


class TurnPlan(ReplyShape):
    title: str
    steps: list[PlanStepOut]
    revision: int


class TurnHelper(ReplyShape):
    """A helper agent the turn asked, as its last `agent_asked` frame said."""

    call_id: str
    agent_id: str
    agent_name: str
    question: str
    status: Literal["started", "finished"]
    summary: str | None = None
    thread_id: str | None = None
    run_id: str | None = None
    steps_hidden: bool | None = None
    team_id: str | None = None


class TurnHandoff(ReplyShape):
    """A hand-over inside the reply: `at` is how many characters of the reply came before it. The message handed over
    is the reply's text after `at`, so it is not repeated here."""

    to: str
    to_name: str
    at: int


class TurnBlocks(ReplyShape):
    """How the turn worked, kept on the reply so a reload draws what the stream drew: its first mode, its plan as last
    sent, each helper asked and each hand-over. Rebuilt from the run's events like the rest of the message."""

    mode: ModeStep | None = None
    plan: TurnPlan | None = None
    helpers: list[TurnHelper] | None = None
    handoffs: list[TurnHandoff] | None = None


# A message's `turn` names TurnBlocks before it is defined; resolved here so a reply's type is complete.
ChatMessage.model_rebuild()


class HandoffEvent(ServiceShape):
    """The conversation was handed to another agent, with the message it starts from: the chat's `handoff` event and
    the thread stream's handoff frame."""

    type: Literal["handoff"] = "handoff"
    to: str
    to_name: str
    message: str


# What the reply is doing to a document, told as it happens.
class ItemOpenEvent(WireModel):
    type: Literal["item_open"] = "item_open"
    id: str
    number: int
    kind: ItemKind
    title: str
    revision: int


class ItemWorkingEvent(WireModel):
    type: Literal["item_working"] = "item_working"
    id: str
    pieces: list[str]


class ItemSavedEvent(WireModel):
    type: Literal["item_saved"] = "item_saved"
    id: str
    revision: int
    changed: list[str]


class ItemFailedEvent(WireModel):
    type: Literal["item_failed"] = "item_failed"
    id: str
    pieces: list[str]
    code: str
    message: str


class QuestionEvent(WireModel):
    type: Literal["question"] = "question"
    id: str
    text: str
    choices: list[QuestionChoice]
    answer: QuestionReply | None = None


class DoneEvent(WireModel):
    type: Literal["done"] = "done"
    message: ChatMessage
    # The ways of working the turn used, in order; absent on a reply that ran no turn.
    modes: list[ModeStep] | None = None


class ErrorEvent(WireModel):
    type: Literal["error"] = "error"
    message: str
    partial: ChatMessage
    # Why, when the model endpoint refused the call: rate_limited, key_budget_exhausted, sensitivity_not_cleared.
    code: str | None = None
    # The error model's kind and whether Try again can help (ops_contracts.errors.CODES); `message` is then the
    # sentence an end user reads, never a code or an exception's text.
    kind: Literal["input", "refused", "upstream", "timeout", "internal"] | None = None
    retryable: bool | None = None


ChatStreamEvent = (
    StartEvent
    | StatusEvent
    | ToolStartEvent
    | ToolEndEvent
    | WidgetEvent
    | PartEvent
    | TextEvent
    | ReplaceEvent
    | CitationsEvent
    | ModeEvent
    | PlanEvent
    | AgentAskedEvent
    | HandoffEvent
    | ItemOpenEvent
    | ItemWorkingEvent
    | ItemSavedEvent
    | ItemFailedEvent
    | QuestionEvent
    | DoneEvent
    | ErrorEvent
)
