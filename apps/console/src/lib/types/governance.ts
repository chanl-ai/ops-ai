/**
 * Governance: what the gateways did (tool and model calls), who changed what (audit), and what each workflow
 * identity may reach (access). Every list is scoped to the current team by the API.
 */

// ── Gateway calls ──────────────────────────────────────────────────────────

/** The data gateway fronts bank systems and knowledge; the AI gateway fronts models. */
export type GatewayKind = 'data' | 'ai';
export type CallOperation = 'read' | 'write' | 'completion';
/** How a write was authorised: a person's approval token, a gate policy that auto-approves, or none (reads, model calls). */
export type ApprovalKind = 'person' | 'policy' | 'none';
/** `replayed`: the same approved write sent again; it ran nothing and returned the first call's result (`replayOf`). */
/** `running`: a write the gateway received and has not finished; whether it happened is not known yet. */
export type CallStatus = 'ok' | 'error' | 'denied' | 'awaiting_approval' | 'replayed' | 'running';

export interface CallApproval {
  kind: ApprovalKind;
  /** Approval token the gateway checked before running the write. */
  tokenId?: string;
  by?: string;
  at?: string;
  reviewId?: string;
  policyName?: string;
  policyVersion?: number;
}

export interface ToolCallRow {
  id: string;
  at: string;
  gateway: GatewayKind;
  workflowId: string;
  workflowName: string;
  agentSlug: string;
  agentName: string;
  runId: string;
  caseId?: string;
  /** `place_wire_hold` for a tool, the model alias for a model call. */
  target: string;
  /** The tool's title (`Read a record`) and its app's name (`Salesforce`), from tools-service's call log. */
  title?: string | null;
  app?: string | null;
  /** Bank system or module for a tool; the resolved model for a model call. */
  system: string;
  operation: CallOperation;
  /** The record the call was bound to, e.g. `Wire W-88213`. */
  record?: string;
  approval: CallApproval;
  status: CallStatus;
  latencyMs: number;
  /** Model calls only. */
  tokens?: { input: number; output: number };
  /** Model calls only, in CAD. */
  cost?: number;
  /** Who the call runs as (`sub`): a user for chat and approvals, a workflow identity for workflow steps, a process principal for mailbox runs. Filled by the tools-service executions log. */
  subject?: CallIdentity<'user' | 'workflow' | 'process' | 'service'>;
  /** Whose account of the app the call signed in with: a person's own (by email) or the team account. */
  runAs?: { kind: 'person' | 'team'; email?: string | null; login?: string | null; askedBy?: string | null } | null;
  /** Who acts on the subject's behalf (`act`), e.g. the agent; absent when the subject acts directly. */
  actor?: CallIdentity<'user' | 'agent' | 'workflow' | 'service'>;
  /** The step (idempotency key) within the run. */
  step?: string;
  deploymentId?: string;
  /** The id of the approval token that allowed a write. */
  approvalTokenId?: string;
  decision?: 'allow' | 'deny';
  denyReason?: string;
  /** A failed or refused call: the gateway's code (e.g. `CONNECT_FAILED`, `TOOL_NOT_ADDED`) and its message; for a failed one, the side it broke on. */
  errorCode?: string;
  errorMessage?: string;
  failureSide?: 'ours' | 'upstream';
  /** On a replayed write, the call whose result it returned. */
  replayOf?: string;
  /** Whom the call acted for (an email), from a verified acting-for token. */
  actingFor?: string;
  /** Whose sign-in signed the call in: that person's own, or the team's account; absent when it used no sign-in. */
  credential?: 'person' | 'team';
  /** Where the call came in (the API, an MCP address or the console), and the assistant that sent an MCP call: its own
   * name for itself, or the id of the client a person allowed when they signed in. */
  channel?: 'api' | 'mcp' | 'console';
  clientName?: string;
  clientId?: string;
}

export interface CallIdentity<K extends string> {
  kind: K;
  id: string;
  name: string;
}

export interface ToolCallDetail extends ToolCallRow {
  requestId: string;
  /** Principal the gateway saw, e.g. the workflow identity. */
  identity: string;
  request: unknown;
  response: unknown;
  /** Field paths masked before the payload was stored. */
  redacted: string[];
  /** The gate policy evaluated for this call, with the version in force at the time. */
  policy: { name: string; version: number; rule: string } | null;
  error?: string;
}

/** `runId` is the thread the calls ran for; the Cases run sheet links here with it. */
export type ToolCallFilters = {
  gateway?: string[];
  operation?: string[];
  approval?: string[];
  status?: string[];
  workflowId?: string[];
  runId?: string[];
  /** One tool's calls (its operation name), as its page's Logs tab lists them. */
  tool?: string[];
  /** The calls of an app's tool sets, as the app page's Logs tab lists them. */
  moduleId?: string[];
  /** The calls made through one MCP link, as its Calls tab lists them. */
  link?: string[];
  /** What the call ended as (Ran, Running, Refused or Failed) and the assistant that made it, as the Calls tab filters them. */
  result?: string[];
  assistant?: string[];
  /** A date range, as ISO times: from `since`, before `until`. */
  since?: string[];
  until?: string[];
};

export interface ToolCallStats {
  failed: number;
  errorRate: number;
  /** Refused at the gateway: no grant, or an expired one. */
  denied: number;
  writesApprovedByPerson: number;
  awaitingApproval: number;
  p95Ms: number;
}

// ── Audit ──────────────────────────────────────────────────────────────────

export type AuditAction = 'created' | 'edited' | 'published' | 'approved' | 'rejected' | 'restored' | 'deleted' | 'granted' | 'revoked' | 'connected' | 'login' | 'uploaded' | 'downloaded' | 'legal_hold' | 'invited' | 'joined' | 'role_changed' | 'checked' | 'read' | 'requested' | 'returned' | 'withdrawn';
export type AuditTargetType =
  | 'workflow'
  | 'agent'
  | 'tool'
  | 'knowledge_base'
  | 'source'
  | 'deployment'
  | 'gate'
  | 'review'
  | 'access_grant'
  | 'role'
  | 'member'
  | 'team'
  | 'api_key'
  | 'webhook'
  | 'mailbox'
  | 'integration'
  | 'notifications'
  | 'session'
  | 'model'
  | 'file'
  | 'storage'
  | 'skill'
  | 'template'
  | 'guardrail'
  | 'widget'
  | 'case_type'
  | 'task_type'
  | 'tool_module'
  | 'tool_access'
  | 'egress_host'
  | 'sign_in_policy';

export interface AuditActor {
  kind: 'person' | 'workflow';
  name: string;
  /** Email for a person, principal for a workflow identity. */
  detail: string;
}

export interface AuditEntry {
  id: string;
  at: string;
  actor: AuditActor;
  action: AuditAction;
  target: { type: AuditTargetType; name: string; href?: string };
  teamId: string;
  team: string;
  summary: string;
  diff: { field: string; before?: string; after?: string }[];
  reason?: string;
  requestId: string;
}

/** `changes` is everything but sign-ins, the audit page's first view; `sign_ins` holds them. */
export type AuditView = 'all' | 'changes' | 'publishes' | 'access' | 'deletions' | 'sign_ins';
export type AuditFilters = { action?: string[]; targetType?: string[]; actorKind?: string[]; teamId?: string[] };
export type AuditViewCounts = Record<AuditView, number>;

// ── Access ─────────────────────────────────────────────────────────────────

/** One identity per workflow: the principal its runs use at the data and AI gateways. */
export interface WorkflowIdentity {
  id: string;
  workflowId: string;
  workflowName: string;
  principal: string;
  owner: string;
  team: string;
  status: 'active' | 'suspended';
  grants: number;
  expiringSoon: number;
  lastUsedAt?: string;
}

export type ResourceKind = 'module' | 'knowledge_base';
export type GrantScope = 'read' | 'write';
export type GrantStatus = 'active' | 'expiring' | 'expired';

export interface AccessGrant {
  id: string;
  identityId: string;
  workflowId: string;
  workflowName: string;
  resourceKind: ResourceKind;
  /** `Payments Hub · place_wire_hold` or a knowledge base name. */
  resource: string;
  scope: GrantScope;
  grantedBy: string;
  grantedAt: string;
  /** Every grant expires (spec 03); renewal is a new decision. */
  expiresAt: string;
  status: GrantStatus;
  reason?: string;
}

/** Expiring = active grants inside the expiry window; expired grants have their own view. */
export type GrantView = 'all' | 'expiring' | 'expired';
export type GrantFilters = { workflowId?: string[]; resourceKind?: string[]; scope?: string[]; status?: string[] };

export interface GrantInput {
  workflowId: string;
  resourceKind: ResourceKind;
  resource: string;
  scope: GrantScope;
  /** Required: grants without expiry are not allowed. */
  expiresInDays: number;
  reason: string;
}

export type Capability = 'author' | 'approve' | 'publish';

/** Who may author, approve and publish workflows in a team. */
export interface RoleAssignment {
  id: string;
  principal: string;
  principalKind: 'person' | 'group';
  /** People in the group; 1 for a person. */
  members: number;
  teamId: string;
  team: string;
  capabilities: Capability[];
  addedBy: string;
  addedAt: string;
}

export type RoleFilters = { principalKind?: string[]; capabilities?: string[]; teamId?: string[] };

export interface RoleInput {
  principal: string;
  principalKind: 'person' | 'group';
  teamId: string;
  capabilities: Capability[];
}

export interface AccessStats {
  identities: number;
  activeGrants: number;
  expiringSoon: number;
}

export interface AccessOptions {
  workflows: { id: string; name: string }[];
  modules: { value: string; system: string; access: GrantScope }[];
  knowledgeBases: string[];
  people: string[];
  groups: string[];
  teams: { id: string; name: string }[];
}
