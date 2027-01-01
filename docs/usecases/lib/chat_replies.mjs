// A person's chat with the fraud assistant whose replies are held, for ui use cases about what a page shows while a
// reply is written: the windows, what each one sends, the conversation as the service has it, and a relay whose
// streams can be cut. "(hold N seconds)" in a message holds the scripted model for that long.
import { check, consoleSignIn } from '@ops-ai/usecase-runner/harness';
import { createServer, request as httpRequest } from 'node:http';
import { MAYA, PASSWORD, agents, as } from './workflow_ui.mjs';

export const MESSAGES = /\/v1\/threads\/[^/]+\/runs\/stream$/;
export const CANCEL = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/cancel$/;
export const FOLLOW = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/events\?.*follow=true/;
export const READ = /\/v1\/(chat\/)?threads\/[^/?]+$/;
export const STOPPED = /^\s*Stopped\.( The answer above is what arrived before you stopped it\.)?\s*$/;
/** The one line a stopped reply shows, by whether any of its text is stored. */
export const stoppedLine = (reply) => (reply?.content?.trim() ? 'Stopped. The answer above is what arrived before you stopped it.' : 'Stopped.');
export const NOT_CONFIRMED = 'The reply has not confirmed that it stopped. Reload the page to see how it ended.';
export const HELP = 'What can you help me with?';
export const NEXT = 'And how do I reach you?';
// A stop takes effect at the turn's next call: the wire hold has a tool call after the held one, the question none.
export const WIRE = 'Hold wire W-48213 please';

export const pause = (ms) => new Promise((r) => setTimeout(r, ms));
export const armed = (p) => (p.catch(() => undefined), p);
export const seen = (locator, ms = 30_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);
export const waitFor = async (ready, ms) => {
  for (const end = Date.now() + ms; Date.now() < end; await pause(300)) if (await ready()) return true;
  return false;
};
export const isGet = (route) => route.request().method() === 'GET';
export const isPost = (route) => route.request().method() === 'POST';
/** Answers a request as the service answers a refusal. */
export const refuseWith = (route, status, code, message) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code, message, status } }) });

/** Runs each lane's steps in order and the lanes side by side. A step that throws fails under its own number. */
export const sideBySide = (lanes) =>
  Promise.all(lanes.map(async (steps) => {
    for (const [number, step] of steps) await step().catch((e) => check(`${number} ran to its end`, false, String(e?.stack ?? e).slice(0, 600)));
  }));

/** A relay in front of agents-service whose streams can be cut, or, `silent`, accepted and never answered. */
export async function startRelay() {
  const streams = new Set();
  const relay = { silent: false, size: () => streams.size, cut: () => (streams.forEach((res) => res.destroy()), streams.clear()) };
  const server = createServer((req, res) => {
    const up = httpRequest(`${agents}${req.url}`, { method: req.method, headers: { ...req.headers, host: new URL(agents).host } }, (r) => {
      if (relay.silent) return void r.resume();
      res.writeHead(r.statusCode, r.headers);
      r.pipe(res);
    });
    up.on('error', () => res.destroy());
    res.on('close', () => up.destroy());
    streams.add(res);
    req.pipe(up);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  /** A route handler that sends one method's requests through the relay. */
  relay.route = (method) => (route) => {
    const url = new URL(route.request().url());
    return route.request().method() === method ? route.continue({ url: `http://127.0.0.1:${server.address().port}${url.pathname}${url.search}` }) : route.continue();
  };
  relay.close = () => (server.closeAllConnections(), server.close());
  return relay;
}

/** Maya's conversations on this stack, and the windows she opens on them. */
export async function chatReplies({ browser, consoleUrl, errors }) {
  const maya = await as(MAYA);
  // A token lasts 15 minutes: she signs in again when hers has run out.
  const call = async (path, init = {}, headers = maya) => {
    const ask = () => fetch(`${agents}${path}`, { ...init, headers: { ...headers, ...(init.headers ?? {}) } });
    let r = await ask();
    if (r.status === 401 && headers === maya) {
      Object.assign(maya, await as(MAYA));
      r = await ask();
    }
    return { status: r.status, body: await r.json().catch(() => ({})) };
  };
  const thread = async (agentId) => {
    const r = await call('/v1/chat/threads', { method: 'POST', body: JSON.stringify(agentId ? { agentId, kbIds: [] } : { kbIds: [] }) });
    if (!r.body.data?.id) throw new Error(`setup: chat thread was not created (${r.status})`);
    return r.body.data.id;
  };
  const stored = async (tid) => (await call(`/v1/chat/threads/${tid}`)).body.data?.messages ?? [];
  const last = async (tid) => (await stored(tid)).at(-1);
  /** How many questions the conversation holds. */
  const asked = async (tid) => (await stored(tid)).filter((m) => m.role === 'user').length;
  const answered = (m) => m?.role === 'assistant' && !m.running && !!m.content;
  const over = (tid, ms = 90_000) => waitFor(async () => answered(await last(tid)), ms);
  const running = (tid, ms = 60_000) => waitFor(async () => (await last(tid))?.running === true, ms);
  // A message sent by another page of hers, which the window under test knows nothing of.
  const askElsewhere = (tid, content) => void call(`/v1/threads/${tid}/runs/stream`, { method: 'POST', body: JSON.stringify({ message: { content } }) }).catch(() => undefined);
  /** Stops a reply still held, so none runs on behind the steps after it. */
  const endReply = async (tid) => {
    const m = await last(tid);
    if (m?.running && m.runId) await call(`/v1/threads/${tid}/runs/${m.runId}/cancel`, { method: 'POST' });
  };

  /** A signed-in window of its own, on chat `tid` when given; `clock` puts its time under the script's hand. */
  const open = async (tid, { clock = false } = {}) => {
    const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
    if (clock) await page.clock.install();
    const button = (name) => page.getByRole('button', { name, exact: true });
    const log = page.getByRole('log');
    const w = {
      page,
      log,
      box: page.getByRole('textbox', { name: 'Message' }),
      send: button('Send'),
      stop: button('Stop'),
      stopping: button('Stopping…'),
      retry: button('Retry'),
      working: page.getByText('Still working'),
      line: page.getByTestId('running-line'),
      notSent: page.getByTestId('send-failed'),
      // What the page asked of the service, by address.
      sends: [],
      cancels: [],
      follows: [],
      reads: [],
    };
    page.on('request', (r) => {
      if (r.method() === 'POST' && MESSAGES.test(r.url())) w.sends.push(r.url());
      if (r.method() === 'POST' && CANCEL.test(r.url())) w.cancels.push(r.url());
      if (r.method() === 'GET' && FOLLOW.test(r.url())) w.follows.push(r.url());
    });
    page.on('requestfinished', (r) => r.method() === 'GET' && READ.test(r.url()) && w.reads.push(r.url()));
    w.visit = async (id) => {
      await page.goto(`${consoleUrl}/chat/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await w.box.waitFor({ timeout: 120_000 });
    };
    /** A new chat, open and known to be empty. */
    w.visitEmpty = async () => {
      const id = await thread('ag_fraud');
      await w.visit(id);
      await page.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
      return id;
    };
    w.reload = () => page.reload({ waitUntil: 'domcontentloaded' });
    w.press = (b) => b.click({ timeout: 10_000 }).then(() => true, () => false);
    w.say = async (text) => (await w.box.fill(text), w.press(w.send));
    /** Opens chat `id`, sends `text` there, and resolves with the response its reply streams on. */
    w.askIn = async (id, text) => {
      await w.visit(id);
      await w.box.fill(text);
      const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 180_000 }));
      await w.send.click();
      return sent;
    };
    /** Sends a question in a new chat whose reply is held. The run is stored once the service names it, so a page that
     * reads the conversation then finds a reply that is running. */
    w.begin = async (seconds, text = HELP) => {
      const id = await thread('ag_fraud');
      w.askIn(id, `${text} (hold ${seconds} seconds)`).catch(() => undefined);
      return { tid: id, running: await running(id, 30_000) };
    };
    /** `begin`, then the page reloaded onto the running reply. */
    w.reloadOnto = async (seconds, text) => {
      const held = await w.begin(seconds, text);
      await w.reload();
      return { ...held, joined: await seen(w.line, 45_000) };
    };
    w.times = (text) => log.getByText(text, { exact: true }).count();
    // The reply as its reader sees it at the end: its stored text once, no failure, and no page load after `mark`.
    w.mark = () => page.evaluate(() => void (window.sameLoad = true));
    w.ended = async (id) => {
      const done = await over(id, 120_000);
      const content = (await last(id))?.content ?? '';
      const text = log.getByText(content, { exact: true });
      const shown = !!content && (await seen(text, 30_000));
      await w.working.waitFor({ state: 'hidden', timeout: 30_000 }).catch(() => undefined);
      return {
        done,
        content,
        shown,
        times: content ? await text.count() : 0,
        stillWorking: await w.working.count(),
        failed: (await w.notSent.count()) + (await page.getByTestId('reply-error').count()),
        sameLoad: await page.evaluate(() => window.sameLoad === true),
      };
    };
    /** Leaves chat inside the app, for My connections. */
    w.leaveChat = async () => {
      await page.locator('a[href="/work/connections"]').first().click();
      await page.waitForURL((u) => u.pathname === '/work/connections', { timeout: 20_000 });
    };
    // Past the two and a half minutes a stop is waited for, with a keep-alive of the service in between.
    w.passStopLimit = async () => {
      await page.clock.fastForward(80_000);
      await pause(17_000);
      await page.clock.fastForward(75_000);
    };
    w.close = () => page.context().close();
    if (tid) await w.visit(tid);
    return w;
  };

  /** The stack's first page and first reply can take longer than a step waits, so they are not a step's. */
  const warmUp = async () => {
    const id = await thread('ag_fraud');
    const w = await open(id);
    await w.say(HELP);
    await over(id, 180_000);
    await w.close();
  };
  return { maya, call, thread, stored, last, asked, over, running, askElsewhere, endReply, open, warmUp };
}

/** A reply that `ended` whole: written, shown once, nothing said to have failed, and the page not loaded again. */
export const whole = (e) => e.done && e.shown && e.times === 1 && e.stillWorking === 0 && e.failed === 0 && e.sameLoad;
