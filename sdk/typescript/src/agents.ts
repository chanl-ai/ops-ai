/** Agent lifecycle, chat and test over the generated agents operations. */
/* Agents talks to raw.agents only, so this file does not import the client. */

import { AmbiguousName } from './errors.js';
import type { components } from './generated/agents.js';
import { eachPage, eachRow, pageItems } from './transport.js';

/** An agent's spec document, typed from the service's AgentSpec model; the spec routes carry it as plain JSON. */
export type AgentSpec = components['schemas']['AgentSpec'];

export const PLANNED = 'This command is planned; the public API for it is not shipped.';

function replyText(data: unknown): string {
  if (typeof data === 'string') return data;
  if (!data || typeof data !== 'object') return '';
  const rec = data as Record<string, unknown>;
  for (const key of ['reply', 'content', 'text'] as const) {
    const value = rec[key];
    if (typeof value === 'string') return value;
  }
  return rec.data !== data ? replyText(rec.data) : '';
}

type Read = { version: number; digest?: string | null };
/** A call that runs a model turn: Stop's signal, and its own limit. */
export type Turn = { signal?: AbortSignal; timeoutMs?: number };
/** A draft on gpt-5-mini takes about 50 s, and one that breaks a spec rule is asked again, so a draft or a try waits
 * up to three minutes rather than the client's default. */
export const MODEL_TURN_MS = 180_000;

/** The fields PATCH /agents/{id} still saves; every other one lives in the spec. */
const PATCH_KEYS = new Set(['name', 'note', 'templateId', 'protection', 'baseVersion', 'baseDigest']);
/** Old agent fields the spec holds in another shape, so they cannot be written over it as given. */
const RESHAPED_KEYS = new Set(['patterns', 'guardrails', 'limits']);
/** The brief's fixed headings in its order: [field of an agent's brief, section kind, heading in the spec]. */
const BRIEF_SECTIONS = [
  ['purpose', 'purpose', 'Purpose'],
  ['goal', 'goal', 'Goal'],
  ['howToAnswer', 'how_to_answer', 'How to answer'],
  ['handOff', 'hand_off', 'Hand off when'],
  ['examples', 'examples', 'Examples'],
  ['never', 'never', 'Never'],
  ['success', 'success', 'Success checks'],
] as const;

/** An agent's brief (one field per heading, lists one item a line) as the spec's sections, as the service converts a stored brief. A section with no name is headed by its label in the workspace's list (`labels`, id to label), as the brief editor heads it. */
function briefSections(brief: Record<string, unknown>, labels: Record<string, string> = {}) {
  const sections: { kind: string; heading: string; text: string }[] = [];
  for (const [field, kind, heading] of BRIEF_SECTIONS) {
    const value = brief[field];
    const text = Array.isArray(value) ? value.map(String).join('\n') : String(value ?? '');
    if (text.trim()) sections.push({ kind, heading, text });
  }
  for (const added of (brief.sections as Record<string, unknown>[] | undefined) ?? []) {
    const kind = String(added.kind ?? 'custom');
    sections.push({ kind, heading: String(added.name || labels[kind] || kind), text: String(added.text ?? '') });
  }
  return { sections };
}

/** `fields` naming the copy they were made on: the `version` and `digest` of the agent or skill as `read`. The service refuses a save made from an older copy (`stale_base`), so it never writes over a change saved since. */
export const based = (fields: Record<string, unknown>, read: Read) => ({ ...fields, baseVersion: read.version, baseDigest: read.digest });

/** The eval-run body: no cases runs the saved ones, so `cases` is left out rather than sent empty. */
function evalBody(cases?: unknown[] | { cases: unknown[] }, trigger?: string) {
  const body: Record<string, unknown> = {};
  if (cases !== undefined) body.cases = Array.isArray(cases) ? cases : cases.cases;
  if (trigger !== undefined) body.trigger = trigger;
  return body;
}

export class Agents {
  constructor(private readonly raw: { agents: any }) {}

  list(query: Record<string, unknown> = {}) {
    return eachPage((page) => this.raw.agents.agents_list({ query: page }), query);
  }

  get(id: string) {
    return this.raw.agents.agents_get({ path: { agent_id: id } });
  }

  create(body: Record<string, unknown>) {
    return this.raw.agents.agents_create({ body: body as never });
  }

  /** Saves `fields` on the agent's draft. A rename, note, template or protection alone is a PATCH; any other field (role,
   * instructions, toolIds, collections, model...) is written over the agent's spec and saved as `saveSpec` saves it, since
   * the PATCH route refuses those with `use_spec`. `base` is the agent as last read; left out, the agent is read first. A
   * save from an older copy is refused with `stale_base`. */
  async update(id: string, fields: Record<string, unknown>, base?: Read) {
    // A list row carries no digest, so it cannot name a copy.
    const read = base?.digest ? base : await this.get(id);
    const moved = Object.keys(fields).filter((k) => !PATCH_KEYS.has(k));
    if (!moved.length) return this.raw.agents.agents_update({ path: { agent_id: id }, body: based(fields, read) as never });
    const reshaped = moved.filter((k) => RESHAPED_KEYS.has(k));
    if (reshaped.length) throw new Error(`${reshaped.join(', ')} take a different shape in the spec: export the agent, edit the file and apply it.`);
    if ('templateId' in fields || 'protection' in fields) throw new Error('templateId and protection are saved by themselves, not with spec fields.');
    const { note, templateId: _t, protection: _p, baseVersion: _v, baseDigest: _d, ...change } = fields;
    const view = await this.spec(id);
    const brief = change.brief as Record<string, unknown> | undefined;
    const spec: Record<string, unknown> = { ...view.spec, ...change };
    if (brief && typeof brief === 'object' && BRIEF_SECTIONS.some(([field]) => field in brief)) {
      const unnamed = ((brief.sections as Record<string, unknown>[] | undefined) ?? []).some((s) => !s.name && s.kind && s.kind !== 'custom');
      const listing = unnamed ? await this.instructionSections() : undefined;
      const labels = Object.fromEntries(((listing?.sections as { id?: string; label?: string }[] | undefined) ?? []).filter((s) => s.id && s.label).map((s) => [s.id, s.label]));
      spec.brief = briefSections(brief, labels);
    }
    if (brief && !('instructions' in change)) {
      // A spec holds instructions or a brief; a brief given writes the instructions from it.
      delete spec.instructions;
      spec.promptMode ??= 'brief';
    }
    return this.saveSpec(id, spec, view, typeof note === 'string' ? note : '');
  }

  /** The operations an agent may be granted: published ones, as the agent page's picker lists them. */
  async toolOptions(search?: string): Promise<any[]> {
    const rows: any[] = [];
    for await (const row of eachRow((q) => this.raw.agents.agents_tool_options({ query: q as never }), { search, limit: 50 })) rows.push(row);
    return rows;
  }

  /** One page of the apps whose tools the agent may be granted. `search` also matches tool text and names the matching tools in `matches`. */
  toolApps(agentId: string, params: { search?: string; granted?: boolean; cursor?: string; limit?: number } = {}) {
    return this.raw.agents.agents_tool_apps({ path: { agent_id: agentId }, query: params as never });
  }

  /** One page of one app's tools for the agent. */
  toolAppTools(agentId: string, appId: string, params: { search?: string; granted?: boolean; cursor?: string; limit?: number } = {}) {
    return this.raw.agents.agents_app_tools({ path: { agent_id: agentId, app_id: appId }, query: params as never });
  }

  /** Adds tools (their ids from `toolOptions`) to the agent's draft, keeping the ones it holds. Publish it for the grant to take effect. */
  async grantTools(id: string, tools: string[]) {
    const agent = await this.get(id);
    const held: string[] = agent.toolIds ?? [];
    return this.update(id, { toolIds: [...held, ...tools.filter((t) => !held.includes(t))] }, agent);
  }

  /** What the agent's brief can mention with @, grouped by kind; each item says whether the agent holds it. `ids` (`kind:id` each) answers the labels of what a saved text names. */
  references(search: string, forAgent: string, query: { kind?: string; cursor?: string; limit?: number; ids?: string[] } = {}) {
    return this.raw.agents.agents_references_search({ query: { ...query, forAgent, search: search || undefined } as never });
  }

  /** Grants the agent a tool, knowledge base, skill, agent or workflow its brief mentions, as a new draft. `added` is empty when the agent already held it. */
  addReference(id: string, kind: 'tool' | 'knowledge' | 'skill' | 'agent' | 'workflow', refId: string) {
    return this.raw.agents.agents_add_reference({ path: { agent_id: id }, body: { kind, id: refId } as never });
  }

  /** The workspace's instruction section list: the stored one, or the default. Any signed-in person reads it. */
  instructionSections() {
    return this.raw.agents.agents_get_instruction_sections({});
  }

  /** Replaces the list (needs settings.manage). The server holds up to 8 presets per section and 40 sections. */
  setInstructionSections(listing: unknown) {
    return this.raw.agents.agents_put_instruction_sections({ body: listing as never });
  }

  /** Brings the default list back and returns it (needs settings.manage). */
  resetInstructionSections() {
    return this.raw.agents.agents_reset_instruction_sections({});
  }

  /** What stops the agent's newest draft from being published, each problem with the field it is in. */
  async publishCheck(id: string, version?: number) {
    version ??= (await this.get(id)).version;
    return this.raw.agents.agents_publish_check({ path: { agent_id: id }, query: { version } as never });
  }

  /** With no `cases`, runs the agent's saved cases on its newest version and keeps the run; the reply carries `gate` (`blocked`, `steps`) and `costUsd`. With cases it scores them and keeps nothing. `trigger` (manual or cli) says what started a kept run. */
  eval(id: string, cases?: unknown[] | { cases: unknown[] }, trigger?: 'manual' | 'cli') {
    return this.raw.agents.agents_create_eval_run({ path: { agent_id: id }, body: evalBody(cases, trigger) as never });
  }

  /** The agent's saved eval cases. */
  evalCases(id: string) {
    return this.raw.agents.agents_evals_cases({ path: { agent_id: id } });
  }

  /** Adds cases to the agent's saved ones. */
  addEvalCases(id: string, cases: unknown[] | { cases: unknown[] }) {
    return this.raw.agents.agents_evals_add_cases({ path: { agent_id: id }, body: evalBody(cases) as never });
  }

  /** The agent's kept runs, newest first, as rows without the case results. */
  evalRuns(id: string, query: { page?: number; pageSize?: number } = {}) {
    return this.raw.agents.agents_evals_runs_list({ path: { agent_id: id }, query: { page: 1, pageSize: 25, ...query } as never });
  }

  /** One kept run with its case results. */
  evalRun(runId: string) {
    return this.raw.agents.agents_evals_run({ path: { run_id: runId } });
  }

  validate(definition: Record<string, unknown>) {
    const missing = (['name', 'role'] as const).filter((key) => !definition[key]);
    return {
      ok: missing.length === 0,
      checks: missing.map((field) => ({
        code: 'missing_field',
        field,
        message: `${field} is required`,
        level: 'error',
      })),
    };
  }

  /** The agent as a spec document, with the `version` and `digest` a save names as its base. */
  spec(id: string, version?: number) {
    return this.raw.agents.agents_read_spec({ path: { agent_id: id }, query: { version } as never });
  }

  /** Every rule a save checks, with nothing saved: `ok` and each problem with its JSON pointer. */
  validateSpec(spec: Record<string, unknown>) {
    return this.raw.agents.agents_validate_spec({ body: { spec } as never });
  }

  /** What saving `spec` would change on the draft (or the live version), one change per JSON pointer. */
  diff(id: string, spec: Record<string, unknown>, against: 'draft' | 'live' = 'draft') {
    return this.raw.agents.agents_diff_spec({ path: { agent_id: id }, body: { spec, against } as never });
  }

  /**
   * A draft spec from a description, nothing saved: the `spec`, one section per part, the drafter's `reply` and its
   * `usage`. To revise, pass the current `draft`; parts in `accepted` come back as given and `skipped` stay empty.
   */
  draft(
    description: string,
    options: { draft?: Record<string, unknown>; accepted?: string[]; skipped?: string[]; message?: string; agentId?: string } = {},
    call: Turn = {},
  ) {
    const { accepted = [], skipped = [], ...rest } = options;
    return this.raw.agents.agents_draft_spec({ body: { description, accepted, skipped, ...rest } as never, timeoutMs: call.timeoutMs ?? MODEL_TURN_MS, signal: call.signal });
  }

  /** One test turn of an unsaved spec, no thread kept: a write never runs and a hand-over is reported, not run. */
  trySpec(spec: Record<string, unknown>, say: string, call: Turn = {}) {
    return this.raw.agents.agents_try_spec({ body: { spec, say } as never, timeoutMs: call.timeoutMs ?? MODEL_TURN_MS, signal: call.signal });
  }

  /** The loop kinds a spec may name. */
  loops() {
    return this.raw.agents.agents_list_loops({});
  }

  /** Saves `spec` as the draft. `base` is the spec view it was made on; a newer copy throws StaleBase. */
  saveSpec(id: string, spec: Record<string, unknown>, base: Read, note = '') {
    const body = { spec, baseVersion: base.version, baseDigest: base.digest, ...(note ? { note } : {}) };
    return this.raw.agents.agents_save_spec({ path: { agent_id: id }, body: body as never });
  }

  /** Sets the agent's owner and sponsor (an email of an active member of its team) and declared data class. A field
   * left out stays as it is and null clears it. No draft is saved and what is live does not change. Answers the agent
   * with its `governance`. */
  setGovernance(id: string, change: components['schemas']['GovernanceIn']) {
    return this.raw.agents.agents_set_governance({ path: { agent_id: id }, body: change as never });
  }

  /** The agent as a spec document, the file `apply` takes back. */
  async export(id: string) {
    return (await this.spec(id)).spec;
  }

  /** Every agent with exactly this name, as `list` shows it; an empty array when none. A name is not unique, so no one
   * of them is picked: choose by id. */
  async find(name: string): Promise<any[]> {
    const matches: any[] = [];
    for await (const row of this.list({ search: name, pageSize: 50 })) if ((row as { name?: string }).name === name) matches.push(row);
    return matches;
  }

  /** The one agent with this name, undefined when there is none; two or more throw AmbiguousName. A failed lookup
   * throws its error, so nothing is created on a guess. */
  private async only(name: string): Promise<any | undefined> {
    const matches = await this.find(name);
    if (matches.length > 1) throw new AmbiguousName(name, matches);
    return matches[0];
  }

  /** Deletes the agent. */
  delete(id: string) {
    return this.raw.agents.agents_delete({ path: { agent_id: id } });
  }

  /** Creates the agent from `spec`, or saves it on the agent with the `id` given, else the spec's own id, else the one
   * agent with its name, based on the copy read here. Two agents with the name throw AmbiguousName. A spec that changes
   * nothing saves nothing. Answers `action` (created, saved or unchanged), `agentId` and `version`. */
  async applySpec(spec: Record<string, unknown>, options: string | { note?: string; id?: string } = {}) {
    const { note = '', id } = typeof options === 'string' ? { note: options } : options;
    const wanted = id ?? (typeof spec.id === 'string' ? spec.id : undefined);
    let current: (Read & { agentId: string }) | undefined;
    // An id the caller names must exist; one the spec carries may be another team's or stale, so the name is tried next.
    if (wanted) current = await this.spec(wanted).catch((e: { status?: number }) => (e?.status === 404 && !id ? undefined : Promise.reject(e)));
    if (!current && typeof spec.name === 'string' && spec.name) {
      const named = await this.only(spec.name);
      if (named) current = await this.spec(String(named.id));
    }
    if (!current) {
      const made = await this.raw.agents.agents_create({ body: { spec } as never });
      return { action: 'created', agentId: String(made.id), version: Number(made.version) };
    }
    if (!(await this.diff(current.agentId, spec)).changes.length) return { action: 'unchanged', agentId: current.agentId, version: current.version };
    const saved = await this.saveSpec(current.agentId, spec, current, note);
    return { action: 'saved', agentId: current.agentId, version: Number(saved.version) };
  }

  apply(definition: Record<string, unknown>) {
    if (definition.apiVersion === 'ops.ai/v2') return this.applySpec(definition);
    const body = {
      name: definition.name,
      role: definition.role,
      instructions: definition.instructions,
      model: definition.model,
      channels: definition.channels,
    };
    // The create route takes no brief; it is saved on the new agent's draft, as the Python SDK does.
    const later = Object.fromEntries(['brief', 'promptMode', 'patterns', 'modelSettings'].filter((k) => definition[k] !== undefined).map((k) => [k, definition[k]]));
    const made = this.raw.agents.agents_create({ body: body as never });
    if (!Object.keys(later).length) return made;
    return made.then((agent: Read & { id: string }) => this.update(agent.id, later, agent));
  }

  async publish(id: string, note = '', version?: number) {
    // Left out, the version is the draft's current one, as the Python SDK does.
    version ??= (await this.get(id)).version;
    return this.raw.agents.agents_request_publish({ path: { agent_id: id }, body: { note, version } as never });
  }

  pause(id: string) {
    return this.raw.agents.agents_set_paused({ path: { agent_id: id }, body: { paused: true } as never });
  }

  async chat(id: string, message: string, threadId?: string) {
    let tid = threadId;
    if (!tid) {
      const created = (await this.raw.agents.threads_create({ body: { graph: id.startsWith('agent:') ? id : `agent:${id}` } as never })) as {
        threadId?: string;
        id?: string;
      };
      tid = created.threadId ?? created.id;
    }
    if (!tid) throw new Error('thread create returned no id');
    const stream = await this.raw.agents.threads_stream_run({
      path: { thread_id: tid },
      body: { input: { message } } as never,
    });
    const events: unknown[] = [];
    if (stream && typeof (stream as AsyncIterable<unknown>)[Symbol.asyncIterator] === 'function') {
      for await (const event of stream as AsyncIterable<unknown>) events.push(event);
    } else if (stream) {
      events.push(stream);
    }
    let reply = '';
    const toolCalls: Record<string, any>[] = [];
    for (const event of events) {
      const rec = event && typeof event === 'object' ? (event as { data?: any }) : undefined;
      const data = rec?.data ?? event;
      const text = replyText(data);
      if (text) reply = text;
      const kind = data?.event;
      const payload = data?.data;
      const call = payload?.call ?? payload;
      const name = call?.name ?? call?.tool;
      if (name && ['tool_call', 'tool_start', 'tool_end'].includes(kind) && !toolCalls.some((c) => (c.name ?? c.tool) === name)) toolCalls.push({ ...call, name });
    }
    return { threadId: tid, reply, text: reply, events, toolCalls };
  }

  test(id: string, message: string) {
    return this.raw.agents.agents_test({ path: { agent_id: id }, body: { message } as never });
  }

  trace(id: string, limit = 20) {
    return this.raw.agents.agents_recent_runs({ path: { agent_id: id }, query: { limit } });
  }
}

/** What an agent answered: `String(reply)` and template strings give the reply text, with the rest of the turn beside it. */
export class Reply {
  readonly threadId: string;
  readonly text: string;
  readonly toolCalls: Record<string, any>[];
  readonly events: unknown[];

  constructor(turn: { threadId: string; reply: string; toolCalls?: Record<string, any>[]; events?: unknown[] }) {
    this.threadId = turn.threadId;
    this.text = turn.reply;
    this.toolCalls = turn.toolCalls ?? [];
    this.events = turn.events ?? [];
  }

  /** The reply text, as `chat` returns it in `reply`. */
  get reply(): string {
    return this.text;
  }

  toString(): string {
    return this.text;
  }
}

/** One agent as a handle, from `ops.agent(id)`. `await agent('question')` asks it and keeps the conversation: every call
 * after the first goes to the same thread, so it remembers what was said. `reset()` starts a new thread. */
export interface AgentHandle {
  (message: string): Promise<Reply>;
  readonly id: string;
  /** The thread the next question goes to; undefined until the first one is asked. */
  threadId: string | undefined;
  /** Asks the published agent. `threadId` continues another thread, which is then this handle's thread. */
  chat(message: string, options?: { threadId?: string }): Promise<Reply>;
  /** The next question starts a new thread. */
  reset(): void;
  get(): Promise<any>;
  /** The agent as a spec document, with the `version` and `digest` a save names as its base. */
  spec(version?: number): Promise<any>;
  export(): Promise<any>;
  update(fields: Record<string, unknown>, base?: Read): Promise<any>;
  /** Saves `spec` on this agent, whatever name the spec gives (a rename). */
  applySpec(spec: Record<string, unknown>, note?: string): ReturnType<Agents['applySpec']>;
  diff(spec: Record<string, unknown>, against?: 'draft' | 'live'): Promise<any>;
  /** Asks to publish the draft (or `version`). A team that reviews publishes holds the request for a reviewer. */
  publish(note?: string, version?: number): Promise<any>;
  delete(): Promise<any>;
}

export function agentHandle(agents: Agents, id: string): AgentHandle {
  const ask = async (message: string, options: { threadId?: string } = {}) => {
    const turn = await agents.chat(id, message, options.threadId ?? handle.threadId);
    handle.threadId = turn.threadId;
    return new Reply(turn);
  };
  const handle: AgentHandle = Object.assign((message: string) => ask(message), {
    id,
    threadId: undefined as string | undefined,
    chat: ask,
    reset: () => {
      handle.threadId = undefined;
    },
    get: () => agents.get(id),
    spec: (version?: number) => agents.spec(id, version),
    export: () => agents.export(id),
    update: (fields: Record<string, unknown>, base?: Read) => agents.update(id, fields, base),
    applySpec: (spec: Record<string, unknown>, note = '') => agents.applySpec(spec, { note, id }),
    diff: (spec: Record<string, unknown>, against: 'draft' | 'live' = 'draft') => agents.diff(id, spec, against),
    publish: (note = '', version?: number) => agents.publish(id, note, version),
    delete: () => agents.delete(id),
  });
  return handle;
}
