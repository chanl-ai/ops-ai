/**
 * Chat on agents-service's documented thread routes: a conversation is a thread started with `chat`, a turn is a
 * `message` on POST /v1/threads/{id}/runs/stream, and an approval card is decided as the task it holds
 * (POST /reviews/{id}/decision). Each call is the generated operation of the same name, sent through the same
 * transport. The Python SDK has the same layer (sdk/python/src/ops_ai/_chat.py).
 *
 * A reply streams as `chat.<type>` envelopes; each frame yielded here is the envelope's `data` (`start` naming its
 * `runId`, `status`, `text`, `replace`, `tool_end`, `widget`, `error`, `done` with the stored message) plus the
 * envelope's `seq`, which `resume` picks a dropped reply up after. `say` waits for the whole reply; `stream` yields it.
 */
import type { components } from './generated/agents.js';
import { agentsOperations as G } from './generated/agents-operations.js';
import { type CallArgs, type Operation, PAGE_MAX, eachRow, pageItems, type Transport } from './transport.js';

/** One reply's run as `trace` answers it. */
export type RunTrace = components['schemas']['RunTrace'];

type Obj = Record<string, any>;

const LINKED = 'CONNECTION_NOT_LINKED';
const REASONS: Record<string, string> = { APP_OFF_FOR_TEAM: 'app_off', ACCOUNT_CHOICE_NEEDED: 'account_choice' };
export const WIDGET_ACTIONS = ['approve', 'reject'] as const;

/** Each chat verb and the documented operation it sends. */
export const CHAT_OPERATIONS = {
  agents: G.agents_chat_options,
  default_agent: G.agents_get_default,
  threads: G.threads_list,
  create: G.threads_create,
  get: G.threads_get,
  update: G.threads_update,
  delete: G.threads_delete,
  send: G.threads_stream_run,
  reattach: G.threads_reattach,
  feedback: G.threads_messages_update,
  decide: G.tasks_decide,
  stop: G.threads_cancel_run,
  connectors: G.threads_connectors_list,
  set_connectors: G.threads_connectors_update,
  trace: G.threads_run_trace,
} satisfies Record<string, Operation>;

/** New chat's body: no agent starts on the team's default; `test` is an agent page's Test panel. */
export function threadBody(agent?: string, o: { kbIds?: string[]; test?: boolean; title?: string } = {}): Obj {
  return {
    kbIds: [...(o.kbIds ?? [])],
    ...(o.title ? { title: o.title } : {}),
    ...(agent ? { agentId: agent } : {}),
    ...(o.test ? { test: true } : {}),
  };
}

/** A message, with the skill (and one of its parts) picked for this reply and its inputs, as the / menu sends it. */
export function sendBody(text: string, o: { skill?: string; part?: string; inputs?: Record<string, string> } = {}): Obj {
  const pick = { skillId: o.skill, ...(o.part ? { part: o.part } : {}), ...(o.inputs ? { inputs: o.inputs } : {}) };
  return { content: text, ...(o.skill ? { skill: pick } : {}) };
}

/** An approval card's button as its task's decision: approve (`forChat` is "Allow for this chat"), or reject with a reason. */
export function actionBody(action: string, o: { reason?: string; forChat?: boolean; stepUp?: string } = {}): Obj {
  if (action === 'approve') {
    return { decision: 'approved', ...(o.forChat ? { forChat: true } : {}), ...(o.stepUp ? { stepUpToken: o.stepUp } : {}) };
  }
  if (action === 'reject') {
    if (!o.reason) throw new TypeError('a reject needs a reason, as the card asks for one');
    return { decision: 'rejected', reason: o.reason };
  }
  throw new TypeError(`a card's action is one of ${WIDGET_ACTIONS.join(', ')}, not ${action}`);
}

function cardOf(thread: Obj, widget: string): Obj | null {
  for (const m of thread.messages ?? []) for (const w of m.widgets ?? []) if (w.id === widget) return w as Obj;
  return null;
}

/** One envelope's frame with its seq, or null for a ping or a frame of another kind. */
function frameOf(e: { data?: unknown }): Obj | null {
  const env = e.data as Obj | undefined;
  if (!env || typeof env !== 'object' || !env.data || typeof env.data !== 'object') return null;
  return { ...(env.data as Obj), seq: env.seq };
}

async function* framesOf(events: AsyncIterable<{ data?: unknown }>): AsyncGenerator<Obj> {
  for await (const e of events) {
    const f = frameOf(e);
    if (f) yield f;
  }
}

/** The card a failed tool call shows (the app to connect, or why it cannot be used), or null for any other call. */
export function connectCard(call: Obj): Obj | null {
  const out = call.output;
  let error = out && typeof out === 'object' ? out.error : undefined;
  if (error && typeof error.error === 'object' && error.error) error = error.error;
  if (call.status !== 'failed' || !error || typeof error !== 'object' || (error.code !== LINKED && !(error.code in REASONS))) {
    return null;
  }
  const reason = error.code in REASONS ? { reason: REASONS[error.code] } : {};
  return { ...(error.details ?? {}), ...reason, message: error.message ?? '' };
}

export class Chat {
  constructor(private readonly t: Transport) {}

  private call(name: keyof typeof CHAT_OPERATIONS, args: CallArgs = {}): Promise<any> {
    return this.t.call('agents', CHAT_OPERATIONS[name], args);
  }

  /** The agents New chat offers this person. */
  async agents(): Promise<Obj[]> {
    return pageItems(await this.call('agents'))[0] as Obj[];
  }

  defaultAgent(): Promise<Obj> {
    return this.call('default_agent');
  }

  /** One page of the person's conversations, newest first (`test: true` lists the agent Test panel's). */
  async threads(query: Record<string, unknown> = {}): Promise<Obj[]> {
    return pageItems(await this.call('threads', { query: { conversation: true, ...query } }))[0] as Obj[];
  }

  /** Every conversation `threads` would list, page after page (50 rows a page). */
  async everyThread(query: Record<string, unknown> = {}): Promise<Obj[]> {
    const rows: Obj[] = [];
    const asked = { conversation: true, pageSize: PAGE_MAX, ...query };
    for await (const row of eachRow((q) => this.call('threads', { query: q }), asked)) rows.push(row);
    return rows;
  }

  async start(agent?: string, options: { kbIds?: string[]; test?: boolean; title?: string } = {}): Promise<Obj> {
    const made = (await this.call('create', { body: { chat: threadBody(agent, options) } })) as Obj;
    return this.get(String(made.id ?? made.threadId));
  }

  /** The conversation as the chat reads it: its messages, each with its tool calls and widgets. */
  get(thread: string): Promise<Obj> {
    return this.call('get', { path: { thread_id: thread } });
  }

  rename(thread: string, title: string): Promise<Obj> {
    return this.call('update', { path: { thread_id: thread }, body: { title } });
  }

  /** Sends a message and yields the reply's frames as they stream; `skill`, `part` and `inputs` pick a skill for this reply only. */
  async *stream(
    thread: string,
    text: string,
    options: { skill?: string; part?: string; inputs?: Record<string, string> } = {},
  ): AsyncGenerator<Obj> {
    const body = { message: sendBody(text, options) };
    yield* framesOf(await this.call('send', { path: { thread_id: thread }, body }));
  }

  /** The frames of reply `run` after the one whose seq is `after`, each once, live until its done or error. */
  async *resume(thread: string, run: string, after = 0): AsyncGenerator<Obj> {
    yield* framesOf(await this.call('reattach', { path: { thread_id: thread, run_id: run }, query: { after, follow: true } }));
  }

  /** Sends a message and returns the reply's frames once it has finished. */
  async say(
    thread: string,
    text: string,
    options: { skill?: string; part?: string; inputs?: Record<string, string> } = {},
  ): Promise<Obj[]> {
    const events: Obj[] = [];
    for await (const e of this.stream(thread, text, options)) events.push(e);
    return events;
  }

  /**
   * Decides an approval card (`actionBody`) as the task it holds; answers the card in its new state. 409
   * `approval_changed` when the card's approval is no longer the latest, 409 `already_decided` when the latest was
   * decided otherwise; the same decision again answers 200.
   */
  async act(thread: string, _message: string, widget: string, action: Obj): Promise<Obj> {
    // The name the caller gives is kept. Else the card names its step. A card that is gone names itself, which no
    // step is called, and the service refuses it; a service that gives cards no name is sent none.
    const card = cardOf(await this.get(thread), widget);
    const name = action.approvalId ?? (card ? card.approvalId : widget);
    await this.call('decide', { path: { thread_id: thread }, body: name ? { ...action, approvalId: name } : action });
    return cardOf(await this.get(thread), widget) ?? {};
  }

  /** Stops the reply `run` (the `runId` of its start frame) while it runs: no further model or tool call. */
  stop(thread: string, run: string): Promise<Obj> {
    return this.call('stop', { path: { thread_id: thread, run_id: run } });
  }

  /**
   * Answers a conversation paused on its budget: `continue` (its owner) adds one more allotment, `raise` (who holds
   * chat.manage in its team) sets new caps. The paused turn runs and the conversation comes back with its reply.
   */
  async budget(thread: string, action: 'continue' | 'raise', o: { maxCalls?: number; maxCost?: number } = {}): Promise<Obj> {
    const caps: Obj = {};
    if (o.maxCalls !== undefined) caps.maxCalls = o.maxCalls;
    if (o.maxCost !== undefined) caps.maxCost = o.maxCost;
    if (action === 'raise' && !Object.keys(caps).length) throw new TypeError('a raise names a new call or cost cap');
    const body = { resume: { decision: 'approved', ...(action === 'raise' ? { budget: caps } : {}) } };
    for await (const _ of framesOf(await this.call('send', { path: { thread_id: thread }, body }))) void _;
    return this.get(thread);
  }

  /** Rates a reply (`{ rating: 'up' }`, or down with a reason); null clears it. */
  feedback(thread: string, message: string, feedback: Obj | null): Promise<unknown> {
    return this.call('feedback', { path: { thread_id: thread, message_id: message }, body: { feedback } });
  }

  /**
   * One reply's run, step by step (a reply's `runId`): its loop, version, usage and budget, and each step's time,
   * usage, input and output, masked where the agent masks personal data. `kind` keeps one kind of step.
   */
  trace(thread: string, run: string, options: { kind?: RunTrace['steps'][number]['kind'] } = {}): Promise<RunTrace> {
    return this.call('trace', { path: { thread_id: thread, run_id: run }, query: options.kind ? { kind: options.kind } : {} });
  }

  /** The chat's connectors as its composer picker lists them. */
  async connectors(thread: string): Promise<Obj[]> {
    return [...((await this.call('connectors', { path: { thread_id: thread } })) as Obj).connectors];
  }

  /** Leaves these apps (by id) out of this chat; every other connector stays on. It only narrows. */
  async setConnectors(thread: string, { off }: { off: string[] }): Promise<Obj[]> {
    const made = (await this.call('set_connectors', { path: { thread_id: thread }, body: { off: [...off] } })) as Obj;
    return [...made.connectors];
  }

  remove(thread: string): Promise<unknown> {
    return this.call('delete', { path: { thread_id: thread } });
  }
}
