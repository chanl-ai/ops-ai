"""Wire models for `/v1/tool-modules`, mirroring apps/console/src/lib/types/tool-modules.ts field for field.

Responses are built as dicts and returned through `ok()`; these models document them in openapi.json, and the tests'
contract checker validates every response against that document, so a field added on one side fails a test."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ops_service_kit.http import In, JsonValue, ListResult, Out
from ops_service_kit.names import Name, Name120

from ..environments import ModuleEnvironment, RunKind

Access = Literal["read", "write"]
ModuleType = Literal["mcp", "openapi", "http", "code"]
Method = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
# How an operation's body is sent; none is json.
BodyEncoding = Literal["json", "form", "raw"]
# Whose account a module's calls may sign in with; a connection whose sign-in does not fit is refused.
ModuleSignIn = Literal["team", "person", "person_or_team"]
# `either`, the earlier name, is still taken on input for one release and stored as person_or_team.
ModuleSignInIn = Literal["team", "person", "person_or_team", "either"]
Environment = ModuleEnvironment
BindingSource = Literal["case.account", "case.customerId", "case.id", "case.requesterEmail", "case.queue"]
ChangeKind = Literal["added", "removed", "access_widened", "schema_changed", "binding_changed", "settings"]
FieldType = Literal["string", "number", "integer", "boolean", "object", "array"]


# Shared parts


class SchemaField(Out):
    name: str
    type: FieldType
    required: bool
    description: str | None = None
    format: str | None = None
    enum: list[str] | None = None
    example: str | None = None
    # Sent when a call leaves this optional field out.
    default: str | int | float | bool | None = None


class SubjectBinding(Out):
    arg: str
    bind_to: BindingSource
    mode: Literal["equals", "within"]
    required: bool


class ModuleRef(Out):
    id: str
    name: str


class ConnectionRef(Out):
    id: str
    name: str
    kind: str
    status: Literal["draft", "healthy", "needs_reconnect", "expiring", "revoked", "error"]
    expires_at: str | None = None
    # The account's base address, where the module's paths go.
    base_url: str | None = None


class OperationChange(Out):
    operation: str
    kind: ChangeKind
    detail: str
    major: bool
    # The API patch key this change moves (approvers, approvalMode, amountMax) and the value it stages, so a screen
    # marks the setting without reading the detail text. Unset for a change that is not one setting.
    field: str | None = None
    staged: JsonValue | None = None


# Responses


class PendingReview(Out):
    id: str
    version: str
    requested_by: str
    requested_at: str


class ToolModule(Out):
    id: str
    name: str
    display_name: str
    system: str
    description: str
    type: ModuleType
    status: Literal["draft", "in_review", "published", "revoked"]
    version: str
    major: int
    owner_team: str
    # Where the tools run; null while a plugin's account waits for the sign-in that names its instance.
    endpoint: str | None
    operation_count: int
    access_classes: list[Access]
    approval_state: Literal["draft", "approved", "needs_approval", "expiring", "expired"]
    next_expiry: str | None = None
    pending_approvals: int
    workflows: list[ModuleRef]
    calls24h: int = Field(alias="calls24h")
    error_rate: float
    p95_ms: int = Field(alias="p95Ms")
    reachable: bool
    drift: bool
    connection_id: str | None = None
    connection: ConnectionRef | None
    sign_in: ModuleSignIn = "person_or_team"
    updated_at: str
    # The review waiting on Security, if any: what the Reviews page's Tool modules tab lists.
    pending_review: PendingReview | None = None
    # How many distinct secrets the module's operations read that the tenant has not set.
    unset_secrets: int = 0
    # Null on a module no template made.
    template_id: str | None = None
    protection: Literal["system", "managed"] | None = None
    # Whether the caller may edit it: false for a module another team owns. Absent on a response to a service.
    can_edit: bool | None = None


class SecretNeed(Out):
    """A `{{NAME}}` an operation's headers or path read, and whether the tenant has set it."""

    name: str
    set: bool
    # Set, and readable by this module's team (a secret limited to other teams is refused at call time).
    available: bool = True


class OperationHeader(Out):
    key: str
    value: str


class CodeLimits(Out):
    memory_mb: int
    time_s: float
    calls: int


class CodeSettings(Out):
    """A code operation's function: what runs, the tools it may call and the secrets it may hand them."""

    source: str
    entry: str
    bindings: list[str]
    secrets: list[str]
    limits: CodeLimits


class ModuleOperation(Out):
    id: str
    tool_id: str
    name: str
    description: str
    access: Access
    enabled: bool
    # How the gateway runs it; only `http` operations have a call shape a builder edits.
    executor: Literal["http", "mcp", "stub", "local", "code", "plugin"]
    method: Method | None = None
    path: str | None = None
    # Literals or {{NAME}} secret references; a literal credential is refused on save, so no value here is secret.
    headers: list[OperationHeader] = Field(default_factory=list[OperationHeader])
    # The sign-in header (Authorization, X-Api-Key, Cookie) a tool saved before they were refused still sends:
    # its page says to move the key to the app. Null when it sends none.
    sign_in_header: str | None = None
    body: str | None = None
    body_encoding: BodyEncoding | None = None
    response_transform: str | None = None
    timeout_ms: int | None = None
    input: list[SchemaField]
    masked_output: list[str]
    binding: SubjectBinding | None
    rate_limit_per_min: int
    # None: the team default decides (a write waits unless the team lets its app change without asking).
    requires_approval: bool | None = None
    # The tool's own answer (none, person or reviewer); None follows its app, then the team.
    approval_mode: Literal["none", "person", "reviewer"] | None = None
    reviewer_role: str | None = None
    # What a call of a write does in a chat for the team in view, from the one resolver (the tool's own answer, a team
    # admin's answer for it, its app and the team): waits, who answers, and the level it came from. Null for a read.
    answer: Literal["none", "person", "reviewer"] | None = None
    answer_source: str | None = None
    answer_role: str | None = None
    waits: bool | None = None
    # What calls run right now. Equal to answer and approvers unless a looser change waits for Security, when calls
    # keep the published answer until it is decided. Null for a read.
    live_answer: Literal["none", "person", "reviewer"] | None = None
    live_approvers: int | None = None
    amount_max: float | None = None
    # The write approval policy: distinct approvers (1 or 2) and the team they come from. Whether the person who asked
    # may approve is the Approvals decide cell in the deciding team, not a per-operation setting.
    approvers: int
    # None on a plugin's module, which no team owns: the run's own team approves.
    approver_team: str | None
    # Approving asks the approver for a step-up: set here, whatever the number of approvers.
    step_up: bool
    idempotent: bool
    # Only a person's own sign-in signs its calls: never the team backup.
    needs_person: bool = False
    # The scopes a person's own sign-in must hold to call it; one lacking any is asked to connect again.
    scopes: list[str] = Field(default_factory=list)
    calls24h: int = Field(alias="calls24h")
    error_rate: float
    p95_ms: int = Field(alias="p95Ms")
    approved_workflows: int
    secrets: list[SecretNeed] = Field(default_factory=list[SecretNeed])
    # The mock response: answers a stub executor and every test against the mock.
    stub: JsonValue = None
    # Set for a code operation only.
    code: CodeSettings | None = None


class ModuleApproval(Out):
    id: str
    workflow_id: str
    workflow_name: str
    environment: Environment
    major: int
    operations: list[str]
    constraints: str | None = None
    requested_by: str
    justification: str
    requested_at: str
    decided_by: str | None = None
    decided_at: str | None = None
    status: Literal["requested", "approved", "rejected", "expired", "revoked"]
    expires_at: str | None = None
    reason: str | None = None
    # The Human Tasks review deciding the request and the team whose reviewers decide it; absent on requests
    # made before they went to Reviews.
    review_id: str | None = None
    decider_team: str | None = None


class ToolGrant(ModuleApproval):
    """A workflow's access to one module, as the Access tab lists it across modules."""

    module_id: str
    module_name: str


class ToolGrantList(ListResult[ToolGrant]):
    """GET /v1/tool-modules/grants: one page, with `facets.view` counting active, expiring, requested, expired, ended
    and all."""


class Reachability(Out):
    environment: Environment
    ok: bool
    checked_at: str


class ModuleVersion(Out):
    version: str
    major: int
    status: Literal["draft", "in_review", "published", "deprecated", "revoked"]
    published_at: str | None = None
    published_by: str
    note: str
    changes: list[OperationChange]
    pinned_by: list[ModuleRef]
    reachability: list[Reachability]
    # Its review in agents-service's Reviews: the request id, when it was asked for, who decided, and the
    # reason given for a no.
    review_id: str | None = None
    requested_at: str | None = None
    reviewer: str | None = None
    finding: str | None = None
    # Whether the publish waited for a review, and the publish-review mode it followed.
    review_required: bool | None = None
    policy: Literal["always", "major", "never"] | None = None


class RunContextOption(Out):
    id: str
    label: str
    workflow_id: str
    workflow_name: str
    case_id: str
    bindings: dict[str, str]


class ModuleAuth(Out):
    # The connection's kind (auth/kinds.py), or none.
    kind: str
    header: str | None = None
    # A client certificate is sent, whatever the kind.
    certificate: bool | None = None


class NotSaved(Out):
    """The fields a save left unsaved, named as the patch sends them, and one sentence that says why."""

    fields: list[str]
    message: str


class ToolModuleDetail(ToolModule):
    owner_contacts: list[str]
    auth: ModuleAuth
    timeout_ms: int
    egress_hosts: list[str]
    data_classification: Literal["public", "internal", "confidential", "restricted"]
    operations: list[ModuleOperation]
    pending_changes: list[OperationChange]
    approvals: list[ModuleApproval]
    versions: list[ModuleVersion]
    run_contexts: list[RunContextOption]
    # What the caller may do with it; absent on a response to a service.
    can_delete: bool | None = None
    can_publish: bool | None = None
    can_revoke: bool | None = None
    # Only on a save made while a version waits for Security that applied its stricter approval and refused the rest.
    not_saved: NotSaved | None = None


class ModuleStats(Out):
    modules: int
    operations: int
    calls24h: int = Field(alias="calls24h")
    error_rate: float
    expiring_approvals: int
    expiring_modules: int


class ModuleViewCounts(Out):
    all: int
    needs_approval: int = Field(alias="needs_approval")
    expiring: int
    expired: int
    failing: int
    security_review: int = Field(alias="security_review")


class ModuleList(ListResult[ToolModule]):
    stats: ModuleStats
    view_counts: ModuleViewCounts


class ActivityDay(Out):
    date: str
    count: int
    errors: int
    p95_ms: int = Field(alias="p95Ms")


class ModuleActivity(Out):
    days: list[ActivityDay]
    denied24h: int = Field(alias="denied24h")
    recent: list[ToolCallRow]


class BoundInput(Out):
    arg: str
    value: str
    source: BindingSource


class InvalidField(Out):
    field: str
    message: str


class HeaderOut(Out):
    key: str
    value: str


class TestRequestOut(Out):
    method: str
    url: str
    headers: list[HeaderOut]
    body: str | None = None


class TestLogLine(Out):
    at_ms: float
    message: str


class ModuleTestResult(Out):
    decision: Literal["allow", "deny", "invalid"]
    deny_reason: str | None = None
    deny_message: str | None = None
    invalid: list[InvalidField] | None = None
    test_approval_token: str | None = None
    status: int
    latency_ms: int
    bound: list[BoundInput]
    would_pause: bool
    output: JsonValue
    masked: list[str]
    call_id: str
    # Sandbox target: whether the answer came from the stub (a write) or the real system (a read), and which host.
    stubbed: bool | None = None
    # The mock answer it came from, when the test environment holds one for this input.
    mock_id: str | None = None
    reached_host: str | None = None
    # What was sent (secret values masked), the answer before the transform, why the transform failed, and the
    # gateway's steps in order.
    request: TestRequestOut | None = None
    raw_response: JsonValue = None
    transform_error: str | None = None
    log: list[TestLogLine] = Field(default_factory=list[TestLogLine])


class Skipped(Out):
    id: str
    reason: str


class BulkResult(Out):
    updated: list[str]
    skipped: list[Skipped]


# Requests


class SchemaFieldIn(In):
    name: str
    type: FieldType
    required: bool
    description: str | None = None
    format: str | None = None
    enum: list[str] | None = None
    example: str | None = None
    default: str | int | float | bool | None = None


class SubjectBindingIn(In):
    arg: str
    bind_to: BindingSource
    mode: Literal["equals", "within"]
    required: bool


class DiscoveredOperationIn(In):
    """An operation picked from a source, by name with its confirmed access class. With a source, every other field is
    read from the source again, so a pick made by select-all (a name and access only) is enough."""

    name: Name120
    description: str = ""
    access: Access
    method: Method | None = None
    path: str | None = None
    group: str = ""
    input: list[SchemaFieldIn] = Field(default_factory=list[SchemaFieldIn])


class HeaderIn(In):
    key: str
    value: str


class HttpOperationIn(In):
    name: Name120
    description: str
    access: Access
    method: Method
    url: str
    headers: list[HeaderIn] = Field(default_factory=list[HeaderIn])
    body: str | None = None
    body_encoding: BodyEncoding | None = None


SECRET_NAME = r"^[A-Z][A-Z0-9_]*$"


class CodeLimitsIn(In):
    """What a run may use; runner-service holds each to the deployment's cap whatever is asked."""

    memory_mb: int = Field(default=256, ge=32, le=4096)
    time_s: float = Field(default=10, gt=0, le=600)
    calls: int = Field(default=20, ge=0, le=1000)


class CodeSettingsIn(In):
    source: str = Field(min_length=1, max_length=100_000)
    entry: str = Field(default="main", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    # Tool names the function may call with ops.call, each decided as the caller's own call.
    bindings: list[str] = Field(default_factory=list[str], max_length=50)
    # Secret names the function may hand to a bound read with ops.secret; their values never reach the function.
    secrets: list[Annotated[str, Field(pattern=SECRET_NAME)]] = Field(default_factory=list[str], max_length=20)
    limits: CodeLimitsIn = Field(default_factory=CodeLimitsIn)


class CodeOperationIn(In):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[a-z][a-z0-9_]*$")
    description: str
    access: Access = "read"
    input: list[SchemaFieldIn] = Field(default_factory=list[SchemaFieldIn])
    code: CodeSettingsIn


class ModuleIn(In):
    name: Name120
    display_name: Name
    system: str = ""
    # Optional: the kind follows its operations (http, a source's kind, or code for a function).
    type: ModuleType | None = None
    # The system's base address, for a module with no connection. A module on a connection calls its connection's
    # base address, so a hand-built operation names a path and an endpoint beside the connection is refused.
    endpoint: str = ""
    # Optional: the app the module's calls sign in through; none means auth kind "none".
    connection_id: str | None = None
    sign_in: ModuleSignInIn = "person_or_team"
    operations: list[DiscoveredOperationIn] | None = None
    # Where `operations` were discovered. Given, the service re-reads it and takes each operation's method, path,
    # inputs and headers from there; the caller's copies only pick operations and confirm reads.
    source: ModuleSourceIn | None = None
    http: HttpOperationIn | None = None
    # A code module's first function.
    function: CodeOperationIn | None = None
    unique_name: bool = False
    # Set only by the provisioner: the template slot this record fills and what a person may change of it.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None


class BlankModuleIn(In):
    display_name: Name
    name: Name120
    # Optional: the kind follows the operations added; http until then.
    type: ModuleType | None = None
    description: str | None = None
    # The app whose base address and sign-in its tools use.
    connection_id: str | None = None
    # Set only by the provisioner: the template slot this record fills and what a person may change of it.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None


class ModuleDetailsPatchIn(In):
    display_name: Name | None = None
    description: str | None = None
    sign_in: ModuleSignInIn | None = None
    # Set only by the provisioner: the template slot this record fills and what a person may change of it.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None


class ConnectionIn(In):
    connection_id: str | None


class IdsIn(In):
    ids: list[str]


class OperationPatchIn(In):
    """A field left out is unchanged; `binding: null` removes the binding. The call shape (method, path, headers,
    body, transform, timeout) applies to http operations only; `responseTransform: null` or `timeoutMs: null` clears
    it, back to no transform and the module timeout."""

    method: Method | None = None
    path: str | None = None
    headers: list[HeaderIn] | None = None
    body: str | None = None
    body_encoding: BodyEncoding | None = None
    response_transform: str | None = None
    timeout_ms: int | None = None
    enabled: bool | None = None
    # Still accepted: true is stored as approvalMode "reviewer", false clears it. Send approvalMode instead.
    requires_approval: Annotated[bool | None, Field(deprecated=True)] = None
    # none, person or reviewer; null clears it, back to the app's and team's answer. A stricter answer applies at once;
    # a looser one is a major change that Security reviews (policy.asks_less).
    approval_mode: Literal["none", "person", "reviewer"] | None = None
    reviewer_role: Annotated[str, Field(max_length=64)] | None = None
    rate_limit_per_min: int | None = None
    binding: SubjectBindingIn | None = None
    amount_max: float | None = None
    description: str | None = None
    approvers: int | None = None
    approver_team: str | None = None
    step_up: bool | None = None
    needs_person: bool | None = None
    # Each scope as the system names it, no spaces; [] asks for none beyond the connection's.
    scopes: Annotated[list[Annotated[str, Field(pattern=r"^\S{1,200}$")]], Field(max_length=50)] | None = None
    access: Access | None = None
    # The whole input schema as it should be; fields left out of the list are removed.
    input: list[SchemaFieldIn] | None = None
    # The mock response: what the stub executor and every test write answer; null is back to {"ok": true}.
    stub: JsonValue = None
    # A code operation's function, bindings, secrets and limits as they should be.
    code: CodeSettingsIn | None = None


class NoteIn(In):
    note: str


class ApprovalRequestIn(In):
    workflow_id: str
    environment: Environment
    operations: list[str]
    expires_in_days: int
    justification: str


class DecisionIn(In):
    decision: Literal["approved", "rejected"]
    reason: str | None = None


class RevokeIn(In):
    ids: list[str]
    reason: str


class TestDraftIn(In):
    """The workbench's unsaved transform and mock, tried by one test without staging them. A key left out
    uses the operation's own; `responseTransform: null` runs with no transform."""

    response_transform: str | None = None
    stub: JsonValue = None


class ModuleTestIn(In):
    operation: str
    context_id: str
    target: Literal["stub", "sandbox"]
    input: dict[str, JsonValue]
    simulate_approval: bool = False
    # The person's yes to a Real test run that asks them first (the console's approval card).
    confirmed: bool = False
    draft: TestDraftIn | None = None
    # Values for this one call, by secret name; never stored, logged or returned.
    secret_values: dict[str, str] | None = None
    # The kind of run a Real run is; test unless the person picks production.
    environment: RunKind = "test"


class ToolRunIn(In):
    """One run of one tool from its page: Mock answers from its mock and reaches nothing, Real is the gateway
    call, with every check, in the environment picked."""

    mode: Literal["mock", "real"]
    input: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    # The kind of run a Real run is; left out, test: it uses the app's sandbox account when it has one, and a write on
    # a live account waits for a person.
    environment: RunKind | None = None
    # The person's yes to a Real run that asks them first.
    confirmed: bool = False


class ToolTryIn(In):
    """One tool tried from a skill path or a workflow step: a read runs, a write comes back as a plan and is sent only
    when the same values come back with the plan's id."""

    tool: Name120
    input: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    # App id to account name, as the account picker writes it; none uses the app's test account when it has one.
    accounts: dict[str, str] = Field(default_factory=dict[str, str], max_length=1)
    # The id of the plan the person confirmed; the values must be the ones planned.
    plan_id: str | None = Field(default=None, max_length=80)


class TryPlanRequest(Out):
    method: str
    url: str
    body: str | None = None


class TryPlan(Out):
    """What a write would send: the tool, the values, the system and account, and an http operation's request."""

    tool: str
    access: str
    input: JsonValue
    system: str | None = None
    connection_id: str | None = None
    test_account: bool = False
    request: TryPlanRequest | None = None


class ToolTryResult(Out):
    # ran: a read ran; planned: a write was shown, not sent; sent: a confirmed write ran; refused: the gateway refused.
    kind: Literal["ran", "planned", "sent", "refused"]
    access: Access
    call_id: str
    # Whether the try runs on a live account, which the confirm says plainly.
    live: bool
    account: str | None = None
    plan_id: str | None = None
    plan: TryPlan | None = None
    ok: bool | None = None
    output: JsonValue = None
    status: int | None = None
    reasons: list[str] = Field(default_factory=list[str])
    # A confirm sent again: the first send's call, whose answer this is; nothing was sent twice.
    replay_of: str | None = None
    request: TestRequestOut | None = None
    log: list[TestLogLine] = Field(default_factory=list[TestLogLine])


class ToolRunResult(ModuleTestResult):
    # True when the answer came from a mock, never the system: every Mock run, and a Real one the test environment's
    # mock answers for this input.
    mocked: bool


# Executions


class CallIdentity(Out):
    kind: str
    id: str
    name: str


class CallApproval(Out):
    kind: Literal["person", "policy", "none"]
    token_id: str | None = None
    # The people the approval token names (executions.call_row).
    by: str | None = None


class CallRunAs(Out):
    """Whom a call ran as: a person (by the email their acting-for token named) or the team's login, with the
    login's name and the person who asked."""

    kind: Literal["person", "team"]
    email: str | None = None
    login: str | None = None
    asked_by: str | None = None


class ToolCallRow(Out):
    """One gateway call as the console's ToolCallRow, with the identity fields the executions log fills."""

    id: str
    at: str
    gateway: Literal["data", "ai"]
    workflow_id: str
    workflow_name: str
    agent_slug: str
    agent_name: str
    run_id: str
    case_id: str | None = None
    target: str
    system: str
    # The tool's display name and its app's: what a chat, an approval and the log show in place of `target`.
    title: str | None = None
    app: str | None = None
    operation: Literal["read", "write", "completion"]
    record: str | None = None
    approval: CallApproval
    status: Literal["ok", "error", "denied", "awaiting_approval", "replayed", "running"]
    latency_ms: int
    subject: CallIdentity | None = None
    actor: CallIdentity | None = None
    step: str | None = None
    deployment_id: str | None = None
    approval_token_id: str | None = None
    decision: Literal["allow", "deny"] | None = None
    deny_reason: str | None = None
    # A failed or refused call: the executor's or the gateway's code and message, and the side a failed one broke on.
    error_code: str | None = None
    error_message: str | None = None
    failure_side: Literal["ours", "upstream"] | None = None
    # The call a replayed write repeated: it ran nothing and returned that call's result.
    replay_of: str | None = None
    # The log's outcome as recorded (ok, replayed, error, refused, in_progress, running); `status` maps it for display.
    outcome: str | None = None
    # The row whose call carries the write's side effect (the claim), as opposed to a refusal or a replay of it.
    effect: bool = False
    # The kind of run the call was made in and the account that signed it in; absent on older rows.
    environment: RunKind | None = None
    connection_id: str | None = None
    # Where the call came in: POST /v1/calls or the MCP server, and the assistant that sent an MCP call.
    channel: Literal["api", "mcp", "console"] | None = None
    client_name: str | None = None
    # The assistant a person allowed when they signed in (platform-service's client id).
    client_id: str | None = None
    acting_for: str | None = None
    credential: Literal["person", "team"] | None = None
    run_as: CallRunAs | None = None


class ExecutionList(ListResult[ToolCallRow]):
    pass


# Discovery and import


class DiscoveredOperation(Out):
    name: str
    description: str
    access: Access
    method: Method | None = None
    path: str | None = None
    group: str
    input: list[SchemaField]


class DiscoveryResult(Out):
    """A source as discovery read it: its meta and how many operations it lists. The operations are stored for 24
    hours for the person who asked, and read a page at a time from GET /v1/tool-modules/discoveries/{id}/operations."""

    id: str
    type: ModuleType
    system: str
    suggested_name: str
    version: str
    endpoint: str
    warnings: list[str]
    # No operation carries an auth header: imported as is, calls go out with no credentials.
    no_auth: bool = False
    operation_total: int


class DiscoveredOperationRow(DiscoveredOperation):
    # The module the discovery was made for already has an operation of this name: an import skips it.
    added: bool


class DiscoveredOperationList(ListResult[DiscoveredOperationRow]):
    # How many operations matching the search and filters the module already has, for the picker's count.
    added_total: int


class DiscoveredName(Out):
    name: str
    access: Access


class DiscoveredNames(Out):
    """Every operation matching the search and filters that the module does not have yet, for select-all."""

    data: list[DiscoveredName]


class ModuleSourceIn(In):
    """`{kind: 'mcp', url}` or `{kind: 'openapi', specUrl | fileName | fileId}`, each with an optional connection."""

    kind: Literal["mcp", "openapi"]
    url: str | None = None
    spec_url: str | None = None
    file_name: str | None = None
    file_id: str | None = None
    connection_id: str | None = None


class DiscoverIn(ModuleSourceIn):
    """A source to read, and the module its operations are for (`moduleId`): none while a new module is drafted. A
    module the caller may not change is refused."""

    module_id: str | None = None


class ImportOperationsIn(In):
    source: ModuleSourceIn
    operations: list[DiscoveredOperationIn]


class ReviewDecisionIn(In):
    """A decision made in Reviews, sent by agents-service."""

    request_id: str
    version: str
    decision: Literal["approved", "rejected", "returned"]
    reason: str | None = None
    by: str | None = None


# ModuleActivity names ToolCallRow before it is defined.
ModuleActivity.model_rebuild()
