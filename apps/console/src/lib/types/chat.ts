import type { Citation, CitedPiece } from './knowledge';
import type { RetrievalTrace } from './knowledge-retrieval';
import type { ListParams, ListResult } from './query';
import type { MessagePart } from './widgets';
import type { AppGroupId, AppStateId } from '@/lib/app-state';

export type { Citation, CitedPiece };

/** A live agent people can chat with, with the knowledge bases it reads by default. */
export interface ChatAgent {
  id: string;
  name: string;
  role: string;
  version: number;
  model: string;
  defaultKbIds: string[];
  /** Knowledge bases this agent may search, with display names; the chat picker and chips use these when present. Includes defaultKbIds. */
  kbs?: { id: string; name: string }[];
  /** Starter prompts shown on the new-chat screen. */
  suggestions: string[];
}

// ── Widgets ──
// A widget is the UI an MCP App returns with a tool result. Production renders the app's HTML in a sandboxed
// iframe served through the tool gateway; the mock renders the same payloads with native components so the
// layout, states and actions can be reviewed without a running app.

interface WidgetBase {
  id: string;
  title: string;
  /** The MCP App (server) that produced the widget. */
  app: string;
  /** The tool call whose result the widget renders. */
  tool: string;
  /** The tool's action in words (agents-service call_label); the footer shows this, never `tool`. */
  toolLabel: string;
  /** When the data was read from the system of record. */
  asOf: string;
}

export interface TableWidget extends WidgetBase {
  kind: 'table';
  columns: { key: string; label: string; align?: 'left' | 'right'; tone?: boolean }[];
  rows: Record<string, string | number>[];
  /** Where the full list lives in the app. */
  href?: string;
}

export interface ChartWidget extends WidgetBase {
  kind: 'chart';
  chart: 'bar' | 'line';
  xKey: string;
  /** Unit of the value axis, e.g. "Cases". */
  yLabel?: string;
  series: { key: string; label: string }[];
  data: Record<string, string | number>[];
}

export interface RecordWidget extends WidgetBase {
  kind: 'record';
  subtitle?: string;
  status?: string;
  fields: { label: string; value: string }[];
  href?: string;
}

export type ApprovalState = 'pending' | 'awaiting_second' | 'approved' | 'rejected';

/** A drafted action that waits for a person. Deciding it decides the linked review, so the Reviews queue and audit trail stay the record. */
export interface ApprovalWidget extends WidgetBase {
  kind: 'approval';
  reviewId: string;
  action: string;
  summary: string;
  fields: { label: string; value: string }[];
  risk: 'critical' | 'high' | 'medium' | 'low';
  /** Set when approving changes a production system; the approval is confirmed with this text. */
  consequence?: string;
  /** True when the operation or the workspace is set to ask for a step-up; the console asks for it before approving. Set by the server. */
  stepUp?: boolean;
  /** The paused step the card is for; a decision names it. */
  approvalId?: string;
  state: ApprovalState;
  decidedBy?: string;
  /** Whom the thread waits on while the approval is open: the operation's reviewers, or a second approver. */
  waitingOn?: string;
  /** Whether the reader may decide it now, by the decision route's checks (agents-service); absent from the mock. */
  canDecide?: boolean;
  /** The app asks before changes: the person who asked answers it, with Allow or Deny. */
  askFirst?: boolean;
  reason?: string;
}

export interface FormWidgetField {
  key: string;
  label: string;
  /** Every value is a string: "Yes" or "No", a date as YYYY-MM-DD, a number as digits, several choices a line each. */
  type: 'text' | 'textarea' | 'number' | 'date' | 'select' | 'multi' | 'boolean';
  options?: string[];
  value?: string;
  required?: boolean;
}

export interface FormWidget extends WidgetBase {
  kind: 'form';
  description: string;
  fields: FormWidgetField[];
  submitLabel: string;
  state: 'open' | 'submitted';
  values?: Record<string, string>;
  /** What the submission created, e.g. a case reference. */
  result?: string;
}

export interface MetricWidget extends WidgetBase {
  kind: 'metric';
  metrics: { label: string; value: string; delta?: string; tone?: 'good' | 'bad' | 'neutral' }[];
}

export type ChatWidget = TableWidget | ChartWidget | RecordWidget | ApprovalWidget | FormWidget | MetricWidget;
export type WidgetKind = ChatWidget['kind'];

/** `stepUpToken`: approving a call that needs a step-up needs a re-authentication from the last 5 minutes. */
export type WidgetAction = { type: 'approve'; stepUpToken?: string; forChat?: boolean; approvalId?: string } | { type: 'reject'; reason: string; approvalId?: string } | { type: 'submit'; values: Record<string, string> };

// ── Messages ──

export interface ToolCall {
  id: string;
  name: string;
  /** The call's action in words (agents-service call_label); shown in place of `name`, which is the tool's id. */
  label?: string;
  /** MCP server the tool belongs to. */
  server: string;
  input: Record<string, unknown>;
  output?: unknown;
  /** waiting: held for an approval and not run yet; it reads success or failed once the approval is decided. */
  status: 'running' | 'waiting' | 'success' | 'failed';
  durationMs: number;
  /** The call writes a document. */
  writesDocument?: boolean | null;
  /** Write tools stop at a gate: the call drafts the action and a person decides. */
  gated?: { gate: string; reviewers: string };
  /** Whose login of the app the call ran as: the team's (said under the reply) or the person's own. */
  signedIn?: { whose: 'team' | 'person'; login: string; app: string } | null;
}

export interface MessageFeedback {
  rating: 'up' | 'down';
  reason?: string;
}

/** A file uploaded through the Files API; messages carry its id, never its bytes. */
export interface ChatAttachment {
  fileId: string;
  name: string;
  size: number;
}

/** One memory a reply saved about the person; an episode has no key. */
/** One memory a reply saved, confirmed or asked about. Key and value come only to the memory's person. */
export interface RememberedItem {
  id: string;
  kind: 'preference' | 'procedure' | 'fact' | 'person' | 'case' | 'episode';
  key?: string | null;
  value?: string | null;
  status?: 'active' | 'suggested' | 'conflict' | 'superseded' | 'forgotten' | null;
  decision?: 'new' | 'same' | 'replaces' | 'conflicts' | null;
}

export interface GuardrailAudit {
  kind: 'withheld' | 'retracted';
  text: string;
  guardrail?: { guardrailId: string; version: number; name: string; topic: string; when: 'before' | 'after' | 'corrected' };
  stopReason?: string;
  at?: string;
}

/** One reply's spend, as the thread returns it. */
export interface ReplyUsage {
  calls: number;
  inputTokens: number;
  outputTokens: number;
  /** Two decimal places of the workspace currency. */
  cost: string;
  seconds?: number | null;
}

/** A skill running in a conversation, as the Runtime reports it after a reply (ops_contracts `SkillRunState`). */
export interface SkillRunStep {
  skillId: string;
  version: number;
  name: string;
  step: number;
  stepsTotal: number;
  stepText: string;
}

export interface SkillRun {
  running: (SkillRunStep & { sub?: (SkillRunStep & { slug?: string }) | null }) | null;
  /**
   * How skills ended. `ended` is done, failed, switched or an author's exit name such as blocked. The fields after
   * `atStep` are absent on a reply saved before the Runtime wrote them, and such a reply shows no ending line.
   */
  history: {
    skillId: string;
    version: number;
    name: string;
    ended: string;
    atStep: number;
    /** True while this record is the one of the reply the skill ended in; later replies repeat it without the mark. */
    inReply?: boolean;
    why?: 'check' | 'denied' | 'error' | 'held' | 'exit' | null;
    /** The text of the check that did not pass. */
    check?: string | null;
    /** What the skill's author wrote that this exit means. */
    meaning?: string | null;
  }[];
  holds?: { skillId: string; name: string; step: string; denied: boolean; tools: string[] }[];
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  at: string;
  /** A message this page has just sent: the document it was written about. A stored message has none. */
  openDocument?: string;
  /** Assistant messages: the model that answered, as the provider reported it (e.g. gpt-5.5-2026-04-23). */
  model?: string;
  /** What the reply spent: model calls, tokens, cost and seconds; absent when nothing was recorded. */
  usage?: ReplyUsage;
  /** Assistant messages: the agent that wrote the reply; after a handover it is not the chat's first agent. */
  agentId?: string;
  agentName?: string;
  /** Assistant messages: what this turn saved about the person, shown under the reply. */
  remembered?: RememberedItem[];
  /** Assistant messages: up to three next asks, filled from the turn's data; a click sends one as the next message. */
  followUps?: string[];
  attachments?: ChatAttachment[];
  citations?: Citation[];
  /** How the cited passages were found: queries, filters, scores, precedence. */
  trace?: RetrievalTrace;
  toolCalls?: ToolCall[];
  widgets?: ChatWidget[];
  /** Tool results agents-service shaped (rows, series, record, metric), drawn by the widget registry. */
  parts?: MessagePart[];
  feedback?: MessageFeedback;
  /** Assistant messages: the skill running after this reply and the ones that ended. Optional: the embed draws these types too. */
  skillRun?: SkillRun | null;
  /** Retrieval found nothing above the threshold; the reply says so instead of guessing. */
  noAnswer?: boolean;
  /** The person stopped the reply; the text so far is kept. */
  stopped?: boolean;
  /** The person chose a part of a document and no change to a document succeeded in this reply. */
  documentUnchanged?: boolean;
  /** Why: the reply tried to change more than the chosen part, or that part was removed while it was made. */
  documentUnchangedReason?: 'outside_choice' | 'chosen_part_gone' | null;
  /** Some document holds a change this reply saved, as the store says. */
  documentChanged?: boolean;
  /** The reply failed part-way; the text so far is kept. */
  error?: string;
  /** Set by the page when it lost sight of the reply, so it cannot say how it ended: its own words, shown as they are. */
  pageError?: { title: string; text: string };
  /** Why the model endpoint refused the reply, e.g. `rate_limited`; kept so a reload reads the same as the stream. */
  errorCode?: string;
  /** The failure's kind and whether trying again can help, from the stream's error event (the one error model). */
  errorKind?: 'input' | 'refused' | 'upstream' | 'timeout' | 'internal';
  errorRetryable?: boolean;
  /** The service's answer to whether Retry may run this failed reply again from the call that failed. */
  canRetry?: boolean;
  /** True only on the reply still being written; the page follows its run (`runId`) to the end. */
  running?: boolean | null;
  /** True on the running reply a stop was already asked for: the page shows it as stopping, not as stoppable. */
  stopping?: boolean | null;
  /** The pinned guardrail that refused the question (`before`), replaced the answer with its message (`after`) or had it rewritten once (`corrected`). */
  guardrail?: { guardrailId: string; version: number; name: string; topic: string; when: 'before' | 'after' | 'corrected' };
  /** What a guardrail kept back (`withheld`, never shown) or took back after it was shown (`retracted`). Present only
   *  when the reader may view the audit; the stream never carries it. */
  guardrailAudit?: GuardrailAudit[];
  /** Skills the turn loaded, always-on first. */
  skills?: {
    skillId: string;
    name: string;
    version: number;
    matched: string;
    /** The part of a skill with parts that ran, by its slug. */
    part?: string;
    /** Picked from the / menu, carried from the reply before, loaded on a match, or always on. */
    how?: 'picked' | 'carried' | 'loaded' | 'always' | 'started';
    inputs?: Record<string, string>;
  }[];
  /** The settings the turn ran on, for whoever explains the answer later. */
  settings?: EffectiveSettings;
  /** The conversation's budget ran out at this turn; its numbers are the server's ledger. */
  budget?: BudgetPause;
  /** How the turn worked (mode, plan, helpers, hand-overs), from the stream; client-side only. */
  turn?: TurnBlocks;
  /** The run that wrote this reply; its trace is /chat/<thread>/runs/<runId>. */
  runId?: string;
  /** What the reply's saves are recorded under. A retry or a resumed run keeps the first run's id, so it is not `runId`. */
  turnId?: string | null;
  /** The "which one?" question this reply ended with. */
  question?: DocumentQuestion | null;
}

/** One of the things a "which one?" question offers; `gone` when what it named is no longer there. */
export interface QuestionChoice {
  id: string;
  documentId: string;
  pieceId?: string | null;
  label: string;
  unavailable?: 'gone' | null;
}

export interface DocumentQuestion {
  id: string;
  text: string;
  choices: QuestionChoice[];
  /** What answered it, one of the two; null until then. */
  answer?: { choiceId?: string | null; text?: string | null } | null;
}

/** One way of working a turn used, as the stream's `mode` frame names it. */
export type TurnMode = { mode: 'direct' | 'plan' | 'helpers' | 'sandbox'; reason: string; fixed: boolean; atStep?: number };

/** A turn's plan as the stream's `plan` frame sends it, whole each time it changes. */
export type TurnPlan = { title: string; steps: { id: string; text: string; status: 'pending' | 'doing' | 'done' | 'skipped'; note?: string }[]; revision: number };

/** A helper agent the turn asked: the question, and its answer once it finished. */
export type TurnHelper = {
  callId: string;
  agentId: string;
  agentName: string;
  question: string;
  status: 'started' | 'finished';
  summary?: string;
  /** The helper's own thread and run, sent only to a reader who may open its steps; else `stepsHidden`. */
  threadId?: string | null;
  runId?: string | null;
  stepsHidden?: boolean | null;
  teamId?: string | null;
};

/** A hand-over inside the reply: `at` is how many characters of the reply came before it. */
export type TurnHandoff = { to: string; toName: string; at: number };

/**
 * What the stream said about how the turn worked, kept beside the reply for the session. The service stores none of
 * it on the message, so a reload shows the reply without these blocks.
 */
export interface TurnBlocks {
  mode?: TurnMode;
  plan?: TurnPlan;
  helpers?: TurnHelper[];
  handoffs?: TurnHandoff[];
}

export interface BudgetPause {
  /** The pause's id; an answer names it, so a tab showing an older pause gets 409 stale_pause. */
  id?: string;
  limit: 'calls' | 'tokens' | 'cost';
  spent: string;
  cap: string;
  state: 'waiting' | 'continued' | 'raised';
  answeredBy?: string;
  newCap?: string;
}

/** Continue adds one more allotment (the conversation's owner); raise sets new caps (an admin of its team). */
export type BudgetAnswer = ({ action: 'continue' } | { action: 'raise'; maxCalls?: number; maxCost?: number }) & { pauseId?: string };

export interface ChatThread {
  id: string;
  title: string;
  agentId: string;
  agentName: string;
  agentVersion: number;
  kbIds: string[];
  kbNames: string[];
  pinned: boolean;
  archived: boolean;
  owner: string;
  createdAt: string;
  lastMessageAt: string;
  messageCount: number;
  /** Set while the chat is handed over: the agent it started on, which Back returns to. */
  startAgentId?: string;
  startAgentName?: string;
  /** A builder's test of the agent, set by the server: runs the newest draft, left out of counts and memory. */
  test?: boolean;
  messages: ChatMessage[];
  /** The documents the chat is about, the first it met first: the order the agent numbers them in. */
  documentIds?: string[] | null;
}

export type ChatThreadRow = Omit<ChatThread, 'messages' | 'documentIds'> & { preview: string; widgets: number; citations: number };

export type ChatThreadState = 'active' | 'pinned' | 'archived';

/** Chat lists hold the caller's own chats only, so there is no owner filter. */
/** `documentId` keeps the chats a document was opened beside, made in or changed in. */
export type ChatFilters = { agentId?: string[]; kbIds?: string[]; state?: string[]; documentId?: string[] };

/** The conversations of the shared list contract (`GET /v1/threads?conversation=true`), paged by `page`. */
export type ChatThreadListParams = ListParams<ChatFilters> & {
  /** The sidebar's slice: the pinned chats (up to `pageSize`), then this many of the newest others, in one response. */
  recent?: number;
};

export type ChatThreadList = ListResult<ChatThreadRow>;

/**
 * What a banker asks for on a thread or one message, within the agent's limits. The server's resolver checks each
 * field and refuses one outside the limits with 422 naming it (`overrides.thread.model`); the settings panel offers
 * only what the limits allow, so a person never builds a request that fails.
 */
export interface ChatOverrides {
  model?: string;
  temperature?: number;
  /** Added after the agent's instructions; never replaces them. */
  instructions?: string;
  /** Granted tools switched off; never added. */
  toolsOff?: string[];
  knowledgeBaseIds?: string[];
  budgetUsd?: number;
  outputSchema?: Record<string, unknown>;
  variables?: Record<string, unknown>;
  /** Pinned widgets switched off, composing switched off, a lower cap: widgets narrow only. */
  widgetsOff?: string[];
  composeOff?: boolean;
  widgetsPerTurn?: number;
  /** The account each app's calls use in this chat, app id to account name; over the agent's own. */
  accounts?: Record<string, string>;
}

/** A settings save: a field sent replaces it, null clears it, a field left out keeps what the thread has. */
export type ChatOverridesPatch = { [K in keyof ChatOverrides]?: ChatOverrides[K] | null };

/** The settings a turn ran on, and where each came from: `agent`, `started` (the thread's first bases), `thread` or `turn`. */
export interface EffectiveSettings {
  model: string;
  temperature?: number;
  addedInstructions: string[];
  toolsOff: string[];
  knowledgeBaseIds: string[];
  budgetUsd?: number;
  widgetsOff: string[];
  composeOff: boolean;
  widgetsPerTurn?: number;
  sources: Record<string, string>;
}

export interface NamedRef {
  id: string;
  name: string;
}

/** What the thread's agent lets the banker change, with names, from the API. */
export interface ThreadLimits {
  allowedModels: string[];
  defaultModel: string;
  temperatureMin?: number;
  temperatureMax?: number;
  knowledgeBases: NamedRef[];
  switchableTools: NamedRef[];
  mayAddInstructions: boolean;
  budgetCeilingUsd?: number;
  switchableWidgets: NamedRef[];
  mayCompose: boolean;
  widgetsPerTurn?: number;
}

/**
 * One connector a chat may use, for the composer's picker (GET /v1/threads/{id}/connectors): an app the agent
 * holds tools of, with its app state for the person, or an app the team has off, which grants no tool.
 */
export interface ChatConnector {
  appId: string;
  name: string;
  logo?: string | null;
  /** The app card's state for the person, as tools-service answers it; words and grouping come from lib/app-state.ts. */
  appState: AppStateId;
  appStateReason?: string | null;
  /** Who acts next, as tools-service answers it: the picker's groups. */
  appGroup: AppGroupId;
  /** Whether this chat uses it; every connected connector is on in a new chat. */
  on: boolean;
  /** The person signs in with their own account, so Connect is theirs to press. */
  personal: boolean;
  tools: string[];
  /** The account this chat uses for the app, by name, when the chat or its agent chose one; null uses the default. */
  account?: string | null;
  /** The accounts the chat may use for the app, listed only when it has two or more. */
  accounts?: ChatAccount[];
}

/** One account a chat may use for an app, with what tells it apart; `own` is one of the person's own. */
export interface ChatAccount {
  name: string;
  identity: { label: string; value: string; shown: string }[];
  default: boolean;
  own: boolean;
}

export interface ChatConnectors {
  threadId: string;
  connectors: ChatConnector[];
}

export interface ThreadSettings {
  limits: ThreadLimits;
  overrides?: ChatOverrides;
  effective: EffectiveSettings;
}

export interface ChatThreadInput {
  /** Left out, the chat starts on the team's default agent. */
  agentId?: string;
  kbIds: string[];
  /** Test the agent: granted only to someone who may edit it; each message runs its newest version. */
  test?: boolean;
  /** With `test`, run this saved version instead of the newest (the compare). */
  testVersion?: number;
  title?: string;
  /** Apply to every message in the thread. */
  overrides?: ChatOverrides;
  attachments?: ChatAttachment[];
}

/** `agentId` hands the chat to another agent (an @mention); the agent it started on hands it back. */
export type ChatThreadPatch = Partial<Pick<ChatThread, 'title' | 'pinned' | 'archived' | 'kbIds' | 'agentId'>>;

/** The agent the team's new chats start on; absent until provisioning or a team admin sets one. */
export interface TeamDefaultAgent {
  agentId?: string;
  /** Absent when that agent is no longer live. */
  agentName?: string;
  /** Whether the caller may change it (team.manage, decided by agents-service). */
  canChange?: boolean;
}

export interface SendInput {
  content: string;
  attachments?: ChatAttachment[];
  /** This message only; may narrow the thread's overrides. */
  overrides?: ChatOverrides;
  /** Replace this assistant message with a new answer to the question before it. */
  regenerate?: string;
  /** Run this failed assistant reply again from the model call that failed; calls already answered are not paid again. */
  retry?: string;
  /** Edit this user message: later messages are dropped and the edited question is answered again. */
  edit?: string;
  /** A skill, or one of its parts, picked from the / menu for this reply, with its inputs. */
  skill?: SkillPick;
  /** The person's time zone, for the date the agent is told; the chat hook sets it on every send. */
  timeZone?: string;
  /** The document open beside the chat, which “this document” means to the agent. */
  openDocument?: string;
  /** The part of that document the message is about: its pieces, with the words when only some are chosen, or the piece to add after. */
  selection?: { pieces?: string[]; words?: string; after?: string };
  /** The answer to the question the reply before asked: the choice pressed, or words typed instead. */
  answer?: { questionId: string; choiceId?: string; text?: string };
}

/** A published skill of the team picked for one reply; 422 when the agent's skill menu setting does not offer it. */
export interface SkillPick {
  skillId: string;
  part?: string;
  inputs?: Record<string, string>;
}

/**
 * One event on a reply stream. The shapes map one-to-one onto the Vercel AI SDK UI message stream parts
 * (text-delta, tool-input-available, tool-output-available, data-*, source-document, finish), so a
 * production client can swap the hook internals for `useChat` with a custom transport.
 */
export type ChatStreamEvent =
  | { type: 'start'; userMessage?: ChatMessage; messageId: string; /** The run this reply is; Stop cancels it. */ runId?: string | null }
  | { type: 'status'; phase: 'thinking' | 'retrieving' | 'calling_tool' | 'writing' | 'checking' }
  | { type: 'tool_start'; call: ToolCall }
  | { type: 'tool_end'; call: ToolCall }
  | { type: 'widget'; widget: ChatWidget }
  /** The reply asks which one is meant; the stored message carries the same. */
  | ({ type: 'question' } & DocumentQuestion)
  | { type: 'part'; part: MessagePart }
  | { type: 'text'; delta: string }
  /** The answer streamed so far is replaced: a guarded answer its after-answer check corrected or refused. What was
   *  shown before it is kept as a `retracted` entry of the message's guardrailAudit, for a reader who may view the audit. */
  | { type: 'replace'; text: string }
  | { type: 'citations'; citations: Citation[] }
  /** The first time the turn works a way (automatic mode): answered directly, planned, asked a helper or used the workspace. */
  | { type: 'mode'; mode: 'direct' | 'plan' | 'helpers' | 'sandbox'; reason: string; fixed: boolean }
  /** The turn's plan, sent whole each time it changes; `revision` counts the replans. */
  | {
      type: 'plan';
      title: string;
      steps: { id: string; text: string; status: 'pending' | 'doing' | 'done' | 'skipped'; note?: string }[];
      revision: number;
    }
  /** A helper agent was asked on this turn, then answered. */
  | {
      type: 'agent_asked';
      agentId: string;
      agentName: string;
      question: string;
      status: 'started' | 'finished';
      summary?: string;
      callId: string;
      threadId?: string | null;
      runId?: string | null;
      stepsHidden?: boolean | null;
      teamId?: string | null;
    }
  /** The conversation was handed to another agent. */
  | { type: 'handoff'; to: string; toName: string; message: string }
  /** `modes`: the ways of working the turn used, in order. */
  | {
      type: 'done';
      message: ChatMessage;
      modes?: { mode: 'direct' | 'plan' | 'helpers' | 'sandbox'; reason: string; fixed: boolean; atStep: number }[];
    }
  | { type: 'error'; message: string; partial: ChatMessage; code?: string; kind?: ChatMessage['errorKind']; retryable?: boolean };
