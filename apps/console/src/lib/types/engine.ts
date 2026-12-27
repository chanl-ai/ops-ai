import type { ScheduleView } from './schedules';
import type { RunFailure } from '@/lib/failure-words';
import type { PublishPreview } from './publish-preview';
import type { DocumentRead } from '@/lib/types/domain';

// The workflow runner (agents-service /v1/workflows/node-types, /v1/workflows/definitions, /v1/runs): v2 definitions
// built from registered node types, and runs recorded step by step. v1 workflows stay in domain.ts.

export interface EnginePort {
  name: string;
  /** The connection type, e.g. `main`. */
  connection: string;
  label: string;
}

/** A field of a node type's generated form. `item` is the form of each object in a `list`. */
export interface NodeFormField {
  label: string;
  widget: 'text' | 'textarea' | 'number' | 'date' | 'select' | 'switch' | 'mapping' | 'mappings' | 'list' | 'options' | 'categories' | 'source' | 'json' | 'account';
  help?: string;
  placeholder?: string;
  /** The largest number a `number` field takes; a saved larger one reads as this. */
  max?: number;
  /** Where a `source` field's choices come from: GET /v1/workflows/option-sources, or the definition's own steps. */
  source?: OptionSource;
  /** For a `steps` source: the one step type the list offers (a review's Approves lists app steps only). */
  stepType?: string;
  item?: NodeForm;
  /** For a `mappings` field: the setting whose chosen tool gives the inputs to list. */
  schemaOf?: string;
  /** For a `mapping` field drawn from a tool's input schema: how a typed value is taken. */
  mapping?: { kind?: 'text' | 'number' | 'boolean'; choices?: { value: unknown; label: string }[]; structured?: boolean };
}

/** The form the console generates for a node type's parameters: one field per parameter, in order. */
export interface NodeForm {
  order: string[];
  fields: Record<string, NodeFormField>;
}

export type OptionSource = 'agents' | 'tools' | 'knowledge' | 'workflows' | 'steps' | 'mailboxes';

export interface EngineOption {
  value: string;
  label: string;
  description: string;
}

/** A port that comes or goes with one of the step's settings. */
export interface PortRule {
  parameter: string;
  value: unknown;
  port: string;
}

export interface EngineNodeType {
  id: string;
  version: number;
  group: string;
  label: string;
  description: string;
  /** One plain sentence a builder reads under the step's name. */
  summary?: string;
  /** A few plain sentences behind "How this step works". */
  how?: string;
  /** What "When it fails" says about retries and the time limit for a step that waits; empty when the sheet words the retry policy. */
  tries?: string;
  limit?: string;
  /** What a failure does once the retries are used, in the engine's words: the Error path or a Failed run. */
  fails?: string;
  inputs: EnginePort[];
  outputs: EnginePort[];
  /** A list parameter whose entries become the out ports (a review's options); `outputs` is its default. */
  outputsFrom: string | null;
  /** Out ports every instance has after its own, such as a switch's `otherwise`. */
  extraOutputs?: string[];
  /**
   * An extra out port the instance has while `parameter` is `value` (a review's `timeout` when it expires). `value` may be
   * any JSON value; `"*"` means the parameter is set to anything.
   */
  optionalOutputs?: PortRule[];
  /** A port of `outputs` the instance does not have while `parameter` is `value` (Run workflow's `started` when it waits). */
  outputsUnless?: PortRule[];
  /** JSON Schema of the node's parameters. */
  parameters: Record<string, unknown>;
  effects: string;
  retry: { attempts: number; backoffSeconds: number[] };
  executor: string;
  timeoutSeconds: number;
  ui: NodeForm;
}

export interface EngineNode {
  id: string;
  type: string;
  typeVersion: number;
  name?: string;
  parameters?: Record<string, unknown>;
  /** Where the editor last placed it; the runner ignores it. */
  position?: { x: number; y: number };
}

export interface EngineConnection {
  from: { node: string; port: string };
  to: { node: string; port: string };
}

export interface EngineDefinition {
  schemaVersion: 2;
  id: string;
  name?: string;
  nodes: EngineNode[];
  connections: EngineConnection[];
  [key: string]: unknown;
}

export interface DefinitionCheck {
  /** Null for a check about the whole definition. */
  node: string | null;
  level: string;
  code: string;
  message: string;
  /** The top-level parameter a schema error names, so the editor shows the message under that field. */
  field?: string | null;
}

export interface DefinitionValidation {
  ok: boolean;
  workflowId: string | null;
  digest: string | null;
  checks: DefinitionCheck[];
}

export interface DefinitionPublished {
  workflowId: string;
  version: number;
  digest: string;
  /** False when this exact definition was stored before. */
  created: boolean;
}

/** A version's stage: saved as a draft, in review while a publish request for it is open, live or paused once approved. */
export type DefinitionStage = 'draft' | 'in_review' | 'live' | 'paused' | 'superseded';

export interface DefinitionView {
  workflowId: string;
  name: string;
  version: number;
  digest: string;
  stage: DefinitionStage;
  definition: EngineDefinition;
  versions: { version: number; digest: string; createdAt: string; createdBy: string; stage: DefinitionStage }[];
  /** The version live runs start on; null before the first approval. */
  liveVersion: number | null;
  paused: boolean;
  /** The open publish request, if any. */
  review: { id: string; version: number; requestedBy: string; createdAt: string } | null;
  /** How a person starts it by hand; null for a trigger only its source starts. */
  startForm?: StartForm | null;
  /** What the editor saves to; null until the first change after the newest version. */
  workingCopy: WorkingCopy | null;
  /** A copy made on an older version than the newest (one saved outside the editor since): kept, shown read-only. */
  outdatedCopy?: OutdatedCopy | null;
  /** The copy the next save names: the working copy, else the newest version (`baseOf` reads it). */
  saveBase: { version: number; digest: string };
  /** The schedules saved on this workflow's trigger steps, outside its versions. */
  schedules?: ScheduleView[];
}

/** A workflow's one mutable copy: saved on every change, checks and all, and never run. */
export interface WorkingCopy {
  definition: EngineDefinition;
  digest: string;
  /** The newest version when the copy was first saved. */
  baseVersion: number;
  checks: DefinitionCheck[];
  updatedAt: string;
  updatedBy: string;
}

export interface OutdatedCopy extends WorkingCopy {
  /** The version saved since outside the editor, who saved it and when. */
  newerVersion: number;
  newerBy: string | null;
  newerAt: string | null;
}

export interface WorkingCopySaved {
  workingCopy: WorkingCopy;
  saveBase: { version: number; digest: string };
}

/** One setting of a step that differs: `name`, `type`, `onError`, or `parameters.<key>`. */
export interface FieldChange {
  field: string;
  before?: unknown;
  after?: unknown;
}

export interface StepRef {
  id: string;
  name: string;
  type: string;
}

/** The steps added, removed, changed (every setting, old and new) and moved between two versions of a workflow. */
export interface DefinitionDiff {
  added: StepRef[];
  removed: StepRef[];
  changed: (StepRef & { fields: FieldChange[] })[];
  /** Steps that only moved on the canvas. */
  moved: StepRef[];
  connected: string[];
  disconnected: string[];
  workflow: FieldChange[];
}

/** A side of a comparison: a version number, the live version or the working copy. */
export type DiffSide = number | 'live' | 'working-copy';

/** What publishing the working copy would change, what stops it, and whether the team's policy waits for a review. */
export interface WorkflowPublishPreview extends PublishPreview {
  liveVersion: number | null;
  changes: DefinitionDiff;
  /** The error checks that stop the publish. */
  blockers: DefinitionCheck[];
}

export interface DefinitionPublishRequest {
  id: string;
  status: string;
}

export interface EngineRunInput {
  workflowId: string;
  version?: number;
  input?: Record<string, unknown>;
  runKey?: string;
  mode?: 'live' | 'test';
}

/**
 * How a person starts a workflow by hand, as its trigger declares it: the dialog's title and button, how a run
 * started this way reads in audit, and the form as JSON Schema. The console draws any kind from this alone.
 */
export interface StartForm {
  /** The adapter that runs it, such as email (a test email) or form (the trigger's input schema). */
  kind: string;
  title: string;
  action: string;
  /** How a run started this way reads: "test email", "form". */
  via: string;
  schema: Record<string, unknown>;
  takesFiles: boolean;
}

/** `POST /v1/runs/start`: the start form's values, run through the same entry the trigger's real source uses. */
export interface StartWorkflowInput {
  workflowId: string;
  version?: number;
  mode?: 'live' | 'test';
  values: Record<string, unknown>;
}

export interface EngineRunStarted {
  runId: string;
  workflowId: string;
  version: number;
  digest: string;
  status: string;
  created: boolean;
}

/** `GET /v1/runs`: one workflow, any of several statuses, a page at a time. */
export interface EngineRunsParams {
  workflowId?: string;
  status?: string[];
  page?: number;
  pageSize?: number;
  sortBy?: string;
  sortOrder?: 'asc' | 'desc';
}

export interface EngineRun {
  id: string;
  /** The workflow's display name when the server joins it; the id is shown without it. */
  workflowName?: string;
  /** Who or what started it, named by the server: the parent run's workflow, a mailbox, an agent, a person or a key. */
  startedBy?: { kind: 'run' | 'trigger' | 'agent' | 'person' | 'key'; id: string; name: string; runId?: string };
  /** Whether the signed-in person may cancel it now (runs/cancel, from agents-service); absent from the mock. */
  canCancel?: boolean;
  /** Whether the signed-in person may retry it now: it is Stuck and they may cancel it. */
  canRetry?: boolean;
  /** Whether the signed-in person may redrive it now: it is Failed or Stuck and they may cancel it. */
  canRedrive?: boolean;
  workflowId: string;
  version: number;
  digest: string;
  mode: string;
  status: string;
  outcome: string | null;
  /** The outcome as people read it ("Documents read"), worded by the API; `outcome` stays the key. */
  outcomeText?: string | null;
  error: string | null;
  input: Record<string, unknown> | null;
  output: unknown;
  waiting: { node: string; iteration: number; payload: Record<string, unknown> } | null;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
  finishedAt: string | null;
}

export interface EngineStepAttempt {
  attempt: number;
  status: string;
  effects: string;
  key: string;
  port: string | null;
  input: unknown;
  output: unknown;
  error: string | null;
  startedAt: string;
  finishedAt: string | null;
}

/** One node's step in a run, at one iteration: its last attempt's result, with every attempt below. */
export interface EngineRunStep {
  nodeId: string;
  iteration: number;
  status: string;
  port: string | null;
  input: unknown;
  output: unknown;
  error: string | null;
  attempts: EngineStepAttempt[];
}

export interface EngineRunDetail extends EngineRun {
  steps: EngineRunStep[];
  /** Why it failed, in the one error model: kind, code, message and whether a retry helps; null while it has not. */
  failure?: RunFailure | null;
  /** Once the run has succeeded: the End step it finished on, its outcome and output. */
  result: { node: string | null; name: string | null; outcome: string; output: unknown } | null;
  /** The runs its steps started (Start workflow, once or for each item), in step and item order, each with its status. */
  children?: { nodeId: string; index: number; runId: string; status: EngineRun['status']; outcome: string | null }[];
  /** The files the run was given, in the order its input names them, with the name an upload gave. */
  files?: { id: string; name: string | null }[];
  /** Each Human Task decided in the run: who (named), when, why, and the task it was made on. */
  decisions?: { nodeId: string; iteration: number; reviewId: string; action: string; reason: string | null; by: { kind: string; id: string; name: string } | null; at: string | null }[];
  /** The run told from its steps' output shapes: the email it began with, what it read, and the runs it started. */
  story?: RunStory;
}

/** The email a run began with, when its input has the Email received shape (ops_engine shapes.EMAIL). */
export interface RunEmail {
  from: string;
  subject: string;
  receivedAt: string | null;
  /** Attachments the mailbox did not store, each with the reason in words ("The attachment could not be decoded."). */
  skipped: { name: string; message: string }[];
  /** The stored copy of the text, when the trigger kept one. */
  bodyFile: { fileId: string; name: string } | null;
  /** The email's text as it arrived. */
  body: string;
  mailbox: string | null;
  attachments: { fileId: string; name: string; type: string | null; size: number | null }[];
}

/** A document-read step's result, as the read check draws it. */
export interface RunRead {
  nodeId: string;
  /** The step's name in the workflow. */
  name: string;
  read: DocumentRead;
}

/** A Human Task a run opened: open while it waits on a person. */
export interface RunTask {
  reviewId: string;
  /** The step's name, which is how Human Tasks titles it. */
  title: string;
  open: boolean;
  /** The decision once made, as the option's label reads ("Hold", "Not ours"); null while open. */
  decision: string | null;
  /** In words, from the API: "Hold or flag · waiting for Maya Okafor", "Hold or flag: Hold by Maya Okafor". */
  state: string;
}

/** The case a run opened, as its reader may see it: its subject, customer and its own fields in words. */
export interface RunCase {
  caseId: string;
  subject: string;
  customer: string | null;
  facts: { label: string; value: string }[];
}

/** One run a step started, as a person reads it: what it was about, where it is now, and what it opened. */
export interface RunStoryChild {
  runId: string;
  nodeId: string;
  index: number;
  workflowName: string;
  /** The name of the step that started it. */
  stepName: string;
  /** What the run was about: the step's per-item label, else the item's first text that is not an id (never an index). */
  label: string;
  status: EngineRun['status'];
  outcome: string | null;
  /** The name of the End step it finished on; null until it succeeds. */
  ending: string | null;
  /** Where it is now in words, from the API: the End step's name, "Waiting for a person", "Failed at <step>". */
  state: string;
  cases: RunCase[];
  tasks: RunTask[];
}

export type StorySource = 'person' | 'automation' | 'email';

/** One thing a run did, as a sentence a person reads (agents-service run_story.lines); a case's feed is these too. */
export interface StoryLine {
  at: string | null;
  source: StorySource;
  /** A person's or key's name, an email's sender, or the workflow's name for automation. */
  actor: string;
  text: string;
  /** The run, file, case or Human Task the line is about. */
  href: string | null;
}

export interface RunStory {
  email: RunEmail | null;
  reads: RunRead[];
  /** One level: the runs this run's steps started; what each of those read or started is on its own page. */
  children: RunStoryChild[];
  /** Runs past the first 50 a step started, counted and not listed. */
  childrenMore: number;
  /** What the run did, oldest first. */
  lines: StoryLine[];
}

/** One field an earlier step gives, with the value the acting team's newest finished run gave it (masked, cut). */
export interface SampleField {
  name: string;
  label: string;
  /** What a mapping stores: `$.input.<field>` for the trigger, `$.nodes.<step>.out.<field>` otherwise. */
  path: string;
  sample: string | null;
}

export interface SampleStep {
  id: string;
  name: string;
  kind: string | null;
  installed: boolean;
  fields: SampleField[];
}

/** What a step receives (`GET …/definitions/{id}/sample`): earlier steps' fields and last run values, joined on the server. */
export interface DefinitionSample {
  workflowId: string;
  step: string | null;
  /** False when the saved working copy does not hold the step yet. */
  saved: boolean;
  run: { id: string; version: number; createdAt: string } | null;
  steps: SampleStep[];
  /** The step's own fields: what it gives the steps after it. */
  given?: SampleStep | null;
}
