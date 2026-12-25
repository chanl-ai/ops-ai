// A chat opened while its reply is still being written, by failure mode: the page never rejoins the reply, or joins one
// that has ended or that it is already streaming; replayed text shows twice; a second tab starts a run or is left
// behind; a stream closed mid-reply reads as a failure; a reply whose process died says it is running for ever; silence
// or a dropped connection offers to send a message nobody typed. The page's own hooks run in React and the chat client
// runs as it ships; the network, the clock and the browser's globals are faked. The server keeps each run's frames and
// sends those after the asked seq, as GET /v1/threads/{id}/runs/{run}/events does.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { mock, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import type { QueryClient } from '@tanstack/react-query';
import ts from 'typescript';

import type { LiveTurn } from './chat-queries.ts';
import type { ChatMessage, ChatThread } from '../lib/types/chat.ts';

const src = new URL('../', import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    const base = specifier.startsWith('@/') ? new URL(specifier.slice(2), src) : specifier.startsWith('.') && context.parentURL?.startsWith(src.href) ? new URL(specifier, context.parentURL) : null;
    if (!base) return next(specifier, context);
    const found = ['', '.ts', '.tsx', '/index.ts'].map((end) => new URL(`${base.origin === 'null' ? 'file://' : base.origin}${base.pathname}${end}${base.search}`)).find((url) => /\.tsx?$/.test(url.pathname) && existsSync(fileURLToPath(url)));
    return found ? { url: found.href, shortCircuit: true } : next(specifier, context);
  },
  load(url, context, next) {
    const { pathname, protocol } = new URL(url);
    if (protocol === 'file:' && pathname.endsWith('.json')) return { format: 'module', source: `export default ${readFileSync(fileURLToPath(url), 'utf8')}`, shortCircuit: true };
    if (protocol !== 'file:' || !/\.tsx?$/.test(pathname)) return next(url, context);
    const compilerOptions = { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX };
    return { format: 'module', source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), { compilerOptions, fileName: pathname }).outputText, shortCircuit: true };
  },
});

// What React and the console read of a browser; the page under test draws nothing, so no element is ever made.
const doc = Object.assign(new EventTarget(), { nodeType: 9, activeElement: null, body: null, visibilityState: 'visible', defaultView: globalThis });
const storage = () => {
  const held = new Map<string, string>();
  return { getItem: (k: string) => held.get(k) ?? null, setItem: (k: string, v: string) => void held.set(k, v), removeItem: (k: string) => void held.delete(k) };
};
const heard = new EventTarget();
for (const [name, value] of Object.entries({
  window: globalThis,
  HTMLIFrameElement: class {},
  location: new URL('https://console.example.com/chat/th_1'),
  sessionStorage: storage(),
  localStorage: storage(),
  addEventListener: heard.addEventListener.bind(heard),
  removeEventListener: heard.removeEventListener.bind(heard),
}))
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.parse('2026-12-01T09:00:00Z') });

const React = await import('react');
const { createRoot } = await import('react-dom/client');
const { QueryClient: Client, QueryClientProvider } = await import('@tanstack/react-query');
const { visibleMessages } = await import('../components/chat/visible-messages.ts');
// The toasts put their styles in the page as they load, which needs a real one; React only needs `document` to render.
await import('./chat-queries.ts');
// Chat goes to agents-service as on a deployed console; the rest of the api stays on its sample data.
const { api } = await import('../lib/api/index.ts');
const { createChatOnlyHttp } = await import('../lib/api/http.ts');
api.chat = createChatOnlyHttp('https://agents.example.com');
Object.defineProperty(globalThis, 'document', { value: doc, configurable: true });

const PARTS = ['The daily ', 'wire limit ', 'is $25,000 ', 'for a ', 'personal ', 'account.'];
const ANSWER = PARTS.join('');
const AT = '2026-12-01T09:00:00.000Z';
const QUESTION: ChatMessage = { id: 'm_q', role: 'user', content: 'What is the daily wire limit?', at: AT };
const reply = (run: string, content: string, more: object = {}) => ({ id: `m_${run}`, role: 'assistant', content, at: AT, runId: `run_${run}`, ...more }) as ChatMessage;
const start = (run: string) => ({ type: 'start', messageId: `m_${run}`, runId: `run_${run}`, userMessage: QUESTION });
const text = (...parts: string[]) => parts.map((delta) => ({ type: 'text', delta }));
const done = (run: string) => ({ type: 'done', message: reply(run, ANSWER) });

type Frame = { type: string };
type Open = { run: string; out: ReadableStreamDefaultController<Uint8Array> };

/** agents-service at the network's edge: one conversation, its runs' logged frames, and what the page asked of it. */
class Server {
  messages: ChatMessage[] = [QUESTION];
  reads = 0;
  posts: string[] = [];
  follows: { run: string; after: number }[] = [];
  /** Every new connection to a run fails, as with the network gone. */
  unreachable = false;
  /** What a request to stop a run is answered with: 200, or a refusal's status. */
  cancel = 200;
  private log = new Map<string, { seq: number; frame: Frame }[]>();
  private open: Open[] = [];
  // Seqs rise across the whole conversation and skip numbers: a run's other events are rows of the same log.
  private seq = 20;

  constructor() {
    globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
      await new Promise((r) => setTimeout(r, 5));
      return this.answer(new URL(String(url)), init);
    }) as typeof fetch;
  }

  lastSeq = () => this.seq;

  write(run: string, ...frames: Frame[]) {
    for (const frame of frames) {
      this.seq += 3;
      const row = { seq: this.seq, frame };
      this.log.set(run, [...(this.log.get(run) ?? []), row]);
      for (const o of this.open.filter((x) => x.run === run)) this.send(o, row);
    }
  }
  /** The server ends every open stream itself, with no last frame. */
  close = () => this.open.splice(0).forEach((o) => o.out.close());
  /** The network cuts every open stream. */
  drop = () => this.open.splice(0).forEach((o) => o.out.error(new TypeError('network error')));

  private send(o: Open, { seq, frame }: { seq: number; frame: Frame }) {
    o.out.enqueue(new TextEncoder().encode(`id: ${seq}\ndata: ${JSON.stringify({ event: `chat.${frame.type}`, runId: `run_${o.run}`, seq, data: frame })}\n\n`));
    if (frame.type !== 'done') return;
    this.open = this.open.filter((x) => x !== o);
    o.out.close();
  }

  private stream(run: string, after: number, signal?: AbortSignal | null) {
    const body = new ReadableStream<Uint8Array>({
      start: (out) => {
        const o = { run, out };
        this.open.push(o);
        signal?.addEventListener('abort', () => {
          if (!this.open.includes(o)) return;
          this.open = this.open.filter((x) => x !== o);
          out.error(signal.reason);
        });
        for (const row of this.log.get(run) ?? []) if (row.seq > after) this.send(o, row);
      },
    });
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
  }

  private answer(url: URL, init?: RequestInit): Response {
    const method = init?.method ?? 'GET';
    if (method !== 'GET') this.posts.push(`${method} ${url.pathname}`);
    const events = /^\/v1\/threads\/th_1\/runs\/run_(\w+)\/events$/.exec(url.pathname);
    if (events) {
      const after = Number(url.searchParams.get('after') ?? 0);
      this.follows.push({ run: events[1]!, after });
      if (this.unreachable) throw new TypeError('fetch failed');
      return this.stream(events[1]!, after, init?.signal);
    }
    if (method === 'POST' && /^\/v1\/threads\/th_1\/runs\/run_\w+\/cancel$/.test(url.pathname)) {
      if (this.cancel === 200) return Response.json({ success: true, data: {} });
      return Response.json({ success: false, error: { code: this.cancel === 409 ? 'run_finished' : 'internal', message: 'The run was not stopped.' } }, { status: this.cancel });
    }
    if (method === 'POST' && url.pathname === '/v1/threads/th_1/runs/stream') return this.stream('a', 0, init?.signal);
    if (method === 'GET' && url.pathname === '/v1/threads/th_1') {
      this.reads += 1;
      return Response.json({ success: true, data: { id: 'th_1', title: 'Wire limits', agentId: 'ag_1', kbIds: [], messages: this.messages } });
    }
    return Response.json({ success: false, error: { message: `Not served: ${url.pathname}` } }, { status: 404 });
  }
}

interface Shown {
  thread?: ChatThread;
  live?: LiveTurn;
}
interface Page {
  qc: QueryClient;
  chat: { send: (threadId: string, input: { content: string }) => void };
  /** Every state the page was drawn in, oldest first. */
  drawn: Shown[];
  now: () => Shown;
  close: () => void;
}
const opened: Page[] = [];
let tabs = 0;

/** Opens the conversation in a new tab: its own copy of the hooks' module and an empty cache, as after a reload. */
async function openChat(): Promise<Page> {
  const hooks = await import(new URL(`./chat-queries.ts?tab=${++tabs}`, import.meta.url).href);
  const qc = new Client({ defaultOptions: { queries: { retry: false } } });
  const drawn: Shown[] = [];
  let chat!: Page['chat'];
  const Chat = () => {
    const thread = hooks.useChatThread('th_1').data;
    const live = hooks.useLiveTurn('th_1');
    chat = hooks.useSendMessage();
    hooks.useRejoinReply?.('th_1');
    drawn.push({ thread, live });
    return null;
  };
  const container = Object.assign(new EventTarget(), { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', ownerDocument: doc, textContent: '' });
  const root = createRoot(container as unknown as Element);
  root.render(React.createElement(QueryClientProvider, { client: qc }, React.createElement(Chat)));
  const page: Page = { qc, get chat() { return chat; }, drawn, now: () => drawn.at(-1) ?? {}, close: () => (hooks.abortAllReplies(), root.unmount()) };
  opened.push(page);
  await until(() => !!page.now().thread, 'the conversation is read');
  return page;
}
test.afterEach(() => opened.splice(0).forEach((p) => p.close()));

/** Lets `ms` go by on the page's clock, a step at a time so each answer is handled before the next one. */
async function pass(ms: number, step = 10) {
  for (let at = 0; at < ms; at += step) {
    mock.timers.tick(step);
    for (let i = 0; i < 4; i++) await new Promise((r) => setImmediate(r));
  }
}
/** Waits up to 20 seconds of the page's clock, well under the two minutes a silent reply is given. */
async function until(ready: () => boolean, what: string) {
  for (let i = 0; i < 400 && !ready(); i++) await pass(50, 50);
  assert.ok(ready(), `never happened: ${what}`);
}

const replies = (shown: Shown) => visibleMessages(shown.thread, shown.live).filter((m) => m.role === 'assistant');
const answer = (p: Page) => replies(p.now()).map((m) => m.content).join('|');
const settled = (p: Page) => !p.now().live && answer(p) === ANSWER;

/** What a rejoined reply never shows, at any moment: text twice, a failure, or an offer to send a message again. */
function neverWrong(p: Page) {
  for (const shown of p.drawn) {
    assert.equal(new Set(replies(shown).map((m) => m.id)).size, replies(shown).length, 'one reply is drawn twice');
    for (const m of replies(shown)) assert.ok(ANSWER.startsWith(m.content), `text shown twice or out of order: "${m.content}"`);
    assert.equal(shown.live?.failed, undefined, 'a rejoined reply shows as a message that was not sent');
    assert.doesNotMatch(JSON.stringify(shown), /send it again/i);
  }
}
/** A reply part-way: its first frames are logged and the stored copy holds the same text. */
function partWay(server: Server, parts = 2) {
  server.write('a', start('a'), ...text(...PARTS.slice(0, parts)));
  server.messages = [QUESTION, reply('a', PARTS.slice(0, parts).join(''), { running: true })];
}
/** Opens the conversation and waits until the page has joined its running reply and read the frames logged so far. */
async function rejoin(server: Server): Promise<Page> {
  const page = await openChat();
  await until(() => !!page.now().live?.streaming && server.follows.length > 0, 'the page rejoins the reply');
  await pass(100);
  return page;
}
function finish(server: Server, run: string, from: number) {
  server.messages = [QUESTION, reply(run, ANSWER)];
  server.write(run, ...text(...PARTS.slice(from)), done(run));
}

test('a chat opened on a running reply follows it once, and no other chat does', async () => {
  const running = new Server();
  partWay(running);
  await openChat();
  await pass(2_000);
  assert.deepEqual(running.follows, [{ run: 'a', after: 0 }], 'one follow, from the first frame');

  const finished = new Server();
  finished.messages = [QUESTION, reply('a', ANSWER)];
  await openChat();
  await pass(2_000);
  assert.deepEqual(finished.follows, [], 'a finished reply is not followed');

  // The page that sent the message streams it already, even when the thread read meanwhile says it is running.
  const sending = new Server();
  sending.messages = [];
  const page = await openChat();
  page.chat.send('th_1', { content: QUESTION.content });
  await until(() => sending.posts.length === 1, 'the message is sent');
  partWay(sending);
  await until(() => answer(page).startsWith(PARTS[0]!), 'the reply starts');
  const reads = sending.reads;
  void page.qc.invalidateQueries({ queryKey: ['chat'] });
  await until(() => sending.reads > reads && !!page.now().thread?.messages?.length, 'the thread is read mid-reply');
  finish(sending, 'a', 2);
  await until(() => settled(page), 'the sent reply settles');
  await pass(2_000);
  assert.deepEqual(sending.follows, [], 'the page follows a reply it is already streaming');
});

test('a rejoined reply shows its text once and ends as the stored reply', async () => {
  const server = new Server();
  partWay(server);
  const page = await rejoin(server);
  assert.equal(page.now().live?.runId, 'run_a', 'Stop needs the run to cancel');
  server.write('a', ...text(PARTS[2]!));
  await until(() => answer(page) === PARTS.slice(0, 3).join(''), 'new text joins the replayed text');
  finish(server, 'a', 3);
  await until(() => settled(page), 'the reply settles');
  neverWrong(page);
});

test('two tabs on one running reply both finish it, and neither starts a run', async () => {
  const server = new Server();
  partWay(server);
  const [one, two] = [await openChat(), await openChat()];
  await until(() => !!one.now().live?.streaming && !!two.now().live?.streaming, 'both tabs rejoin the reply');
  finish(server, 'a', 2);
  await until(() => settled(one) && settled(two), 'both tabs settle');
  assert.deepEqual(server.posts, [], 'a rejoin only reads');
});

test('a stream the server closes while the reply runs is joined again after its last frame', async () => {
  const server = new Server();
  partWay(server, 1);
  const page = await rejoin(server);
  const after: number[] = [];
  const closed = async () => {
    after.push(server.lastSeq());
    server.close();
    await until(() => server.follows.length === after.length + 1, `the page connects again after close ${after.length}`);
    await pass(100);
  };
  await closed();
  server.messages = [QUESTION, reply('a', PARTS.slice(0, 2).join(''), { running: true })];
  server.write('a', ...text(PARTS[1]!));
  await until(() => answer(page) === PARTS.slice(0, 2).join(''), 'text written after the close is shown');
  // More closes with nothing between them than the tries a dropped connection gets: a close is not a failure.
  for (let i = 0; i < 4; i++) await closed();
  assert.deepEqual(server.follows.map((f) => f.after), [0, ...after], 'each connection goes on from the last frame read');
  finish(server, 'a', 2);
  await until(() => settled(page), 'the reply settles');
  neverWrong(page);
});

test('a reply whose run died moves to the run that took it over, or settles', async () => {
  const server = new Server();
  partWay(server);
  const page = await rejoin(server);
  // Another process takes the reply over under a new run; the first one's stream ends with no last frame.
  const partial = PARTS.slice(0, 2).join('');
  server.messages = [QUESTION, reply('a', partial, { stopped: true }), reply('b', '', { running: true })];
  server.write('b', start('b'), ...text(PARTS[0]!));
  const reads = server.reads;
  server.close();
  await until(() => server.follows.some((f) => f.run === 'b'), 'the page follows the run that took over');
  assert.equal(server.reads - reads, 1, 'one thread read finds it');
  assert.equal(server.follows.find((f) => f.run === 'b')?.after, 0, 'another run is followed from its first frame');

  // That one dies too and nothing takes over: the page shows what is stored and asks no more.
  server.messages = [QUESTION, reply('a', partial, { stopped: true }), reply('b', PARTS[0]!, { stopped: true })];
  server.close();
  await until(() => !page.now().live && answer(page) === `${partial}|${PARTS[0]}`, 'the page settles on the stored replies');
  const asked = server.follows.length;
  await pass(300_000, 1_000);
  assert.equal(server.follows.length, asked, 'the page keeps asking for a reply that ended');
  neverWrong(page);
});

test('a rejoined reply that goes quiet is looked up and joined again, never offered to send again', async () => {
  const server = new Server();
  partWay(server);
  const page = await rejoin(server);
  const [reads, follows] = [server.reads, server.follows.length];
  await pass(125_000, 1_000);
  assert.ok(server.reads > reads, 'after two silent minutes the thread is read');
  assert.equal(server.follows.length, follows + 1, 'the reply still runs, so it is followed again');
  assert.equal(page.now().live?.streaming, true, 'the page still says it is running');
  finish(server, 'a', 2);
  await until(() => settled(page), 'the reply settles');
  neverWrong(page);
});

test('a connection that keeps dropping is tried three times, then the stored text stays with no offer to send again', async () => {
  const server = new Server();
  partWay(server);
  const page = await rejoin(server);
  server.unreachable = true;
  server.drop();
  await pass(300_000, 1_000);
  assert.equal(server.follows.length - 1, 3, 'three tries after the drop, and no more while the thread says it runs');
  assert.ok(!page.now().live?.streaming, 'the page no longer says it is running');
  assert.equal(answer(page), PARTS.slice(0, 2).join(''), 'the text that arrived stays');
  const shown = replies(page.now())[0]!;
  assert.match(JSON.stringify(page.now().live ?? {}), /connection dropped/i, 'the live turn says why it stopped');
  // An error that says nothing about retrying is judged by its code, which can offer Retry.
  assert.ok(!shown.canRetry && (!shown.error || shown.errorRetryable === false), 'nothing was typed here, so nothing is offered to run again');
  neverWrong(page);
});

const { toast } = await import('sonner');
const SENT = 'And for a business account?';
const cancelOf = (run: string) => `POST /v1/threads/th_1/runs/run_${run}/cancel`;
/** Stop, as the composer's button presses it. */
const pressStop = (p: Page) => (p.chat as unknown as { stop: (threadId: string) => void }).stop('th_1');

/** Sends a message from a page that follows a running reply, and checks the sent turn stays once the follow has ended. */
async function sendOver(page: Page, server: Server, when: string) {
  const from = page.drawn.length;
  page.chat.send('th_1', { content: SENT });
  await until(() => server.posts.length === 1, 'the message is sent');
  await pass(500);
  const since = page.drawn.slice(from);
  assert.ok(since.every((shown) => !!shown.live?.userMessage), `the sent message's turn was wiped by the reply followed before it (${when})`);
  assert.equal(since[0]?.live?.userMessage?.content, SENT, 'the sent message is shown as it is sent');
  assert.ok(page.now().live?.streaming && page.now().live?.userMessage, 'the sent turn is still the one shown');
}

test('a message sent while a rejoined reply runs keeps its own turn when the rejoin ends', async () => {
  const streaming = new Server();
  partWay(streaming);
  await sendOver(await rejoin(streaming), streaming, 'while its stream was open');

  // The same while the follow waits to connect again after a drop.
  const waiting = new Server();
  partWay(waiting);
  const page = await rejoin(waiting);
  waiting.unreachable = true;
  waiting.drop();
  await pass(200);
  await sendOver(page, waiting, 'while it waited to connect again');
});

test('a stop pressed on a rejoined reply also stops the run that takes the reply over', async () => {
  const server = new Server();
  partWay(server);
  const page = await rejoin(server);
  pressStop(page);
  await until(() => server.posts.includes(cancelOf('a')), 'the run being followed is asked to stop');
  // That run dies before it stops and another process takes the reply over under a new run.
  server.messages = [QUESTION, reply('a', PARTS.slice(0, 2).join(''), { stopped: true }), reply('b', '', { running: true })];
  server.write('b', start('b'), ...text(PARTS[0]!));
  server.close();
  await until(() => server.follows.some((f) => f.run === 'b'), 'the page follows the run that took over');
  await pass(500);
  assert.deepEqual(server.posts, [cancelOf('a'), cancelOf('b')], 'the run that took the reply over goes on though Stop was pressed');
});

test('a stop that fails is told to the person, and a stop of a run that already ended is not', async (t) => {
  const told = t.mock.method(toast, 'error', () => 0);
  const failing = new Server();
  failing.cancel = 500;
  partWay(failing);
  pressStop(await rejoin(failing));
  await until(() => failing.posts.includes(cancelOf('a')), 'the run is asked to stop');
  await pass(500);
  assert.equal(told.mock.callCount(), 1, 'a stop the server failed is not told to the person');
  assert.match(String(told.mock.calls[0]!.arguments[0]), /\S/, 'the toast says something');

  told.mock.resetCalls();
  const ended = new Server();
  ended.cancel = 409;
  partWay(ended);
  pressStop(await rejoin(ended));
  await until(() => ended.posts.includes(cancelOf('a')), 'the run is asked to stop');
  await pass(500);
  assert.equal(told.mock.callCount(), 0, 'a run that had already ended is reported as a failed stop');
});

test('a rejoined reply a stop was already asked for shows as stopping and is not asked again', async () => {
  const server = new Server();
  server.write('a', start('a'), ...text(...PARTS.slice(0, 2)));
  server.messages = [QUESTION, reply('a', PARTS.slice(0, 2).join(''), { running: true, stopping: true })];
  const page = await rejoin(server);
  assert.equal(page.now().live?.stopping, true, 'the page does not say the reply is stopping');
  // Stop is already under way, so a press asks the server for nothing more.
  pressStop(page);
  await pass(500);
  assert.deepEqual(server.posts, [], 'the page asked again for a stop already asked for');
});
