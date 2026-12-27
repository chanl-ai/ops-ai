// uc-959 steps 34 to 39: what becomes of a message on the page that sent it when its connection drops, its Retry is
// stopped, or a stop is answered late or never. Each step has a window of its own; `UC_959_STEPS=sent` runs them alone.
import { check, consoleSignIn } from '@ops-ai/usecase-runner/harness';
import { createServer, request as httpRequest } from 'node:http';
import { join } from 'node:path';
import { MAYA, PASSWORD, agents } from '../../lib/workflow_ui.mjs';

const MESSAGES = /\/v1\/threads\/[^/]+\/runs\/stream$/;
const CANCEL = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/cancel$/;
const FOLLOW = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/events\?.*follow=true/;
const READ = /\/v1\/(chat\/)?threads\/[^/?]+$/;
const HELP = 'What can you help me with?';
const NEXT = 'And how do I reach you?';
const NOT_CONFIRMED = 'The reply has not confirmed that it stopped. Reload the page to see how it ended.';
const seen = (locator, ms = 30_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const waitFor = async (ready, ms) => {
  for (const end = Date.now() + ms; Date.now() < end; await pause(300)) if (await ready()) return true;
  return false;
};
const isGet = (route) => route.request().method() === 'GET';
const isPost = (route) => route.request().method() === 'POST';

export async function sentMessageSteps({ browser, consoleUrl, call, thread, errors, shots }) {
  const stored = async (tid) => (await call(`/v1/chat/threads/${tid}`)).body.data?.messages ?? [];
  const last = async (tid) => (await stored(tid)).at(-1);
  const asked = async (tid) => (await stored(tid)).filter((m) => m.role === 'user').length;
  const over = (tid, ms = 90_000) => waitFor(async () => { const m = await last(tid); return m?.role === 'assistant' && !m.running && !!m.content; }, ms);
  const running = (tid) => waitFor(async () => (await last(tid))?.running === true, 60_000);
  // A message sent by another page of Maya's, which the window under test knows nothing of.
  const askElsewhere = (tid, content) => void call(`/v1/threads/${tid}/runs/stream`, { method: 'POST', body: JSON.stringify({ message: { content } }) }).catch(() => undefined);
  const endReply = async (tid) => {
    const m = await last(tid);
    if (m?.running && m.runId) await call(`/v1/threads/${tid}/runs/${m.runId}/cancel`, { method: 'POST' });
  };

  /** Maya's window on a chat, counting what it sends; `clock` puts its time under the script's hand. */
  const open = async (tid, { clock = false } = {}) => {
    const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
    if (clock) await page.clock.install();
    const count = { posts: 0, follows: 0, reads: 0 };
    page.on('request', (r) => {
      if (r.method() === 'POST' && MESSAGES.test(r.url())) count.posts += 1;
      if (r.method() === 'GET' && FOLLOW.test(r.url())) count.follows += 1;
      if (r.method() === 'GET' && READ.test(r.url())) count.reads += 1;
    });
    await page.goto(`${consoleUrl}/chat/${tid}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    const button = (name) => page.getByRole('button', { name, exact: true });
    const w = { page, count, log: page.getByRole('log'), box: page.getByRole('textbox', { name: 'Message' }), send: button('Send'), stop: button('Stop'), retry: button('Retry'), stopping: button('Stopping…'), notSent: page.getByTestId('send-failed') };
    await w.box.waitFor({ timeout: 120_000 });
    w.press = (b) => b.click({ timeout: 10_000 }).then(() => true, () => false);
    w.say = async (text) => (await w.box.fill(text), w.press(w.send));
    w.times = (text) => w.log.getByText(text, { exact: true }).count();
    w.close = () => page.context().close();
    // Past the two and a half minutes a stop is waited for, with a keep-alive of the service in between.
    w.passStopLimit = async () => {
      await page.clock.fastForward(80_000);
      await pause(17_000);
      await page.clock.fastForward(75_000);
    };
    return w;
  };

  /** A relay in front of agents-service whose streams can be cut, or, `silent`, accepted and never answered. */
  const startRelay = async () => {
    const streams = new Set();
    const relay = { silent: false, cut: () => (streams.forEach((res) => res.destroy()), streams.clear()) };
    const server = createServer((req, res) => {
      const up = httpRequest(`${agents}${req.url}`, { method: req.method, headers: { ...req.headers, host: new URL(agents).host } }, (r) => {
        if (relay.silent) return void r.resume();
        res.writeHead(r.statusCode, r.headers);
        r.pipe(res);
      });
      up.on('error', () => res.destroy());
      streams.add(res);
      req.pipe(up);
    });
    await new Promise((r) => server.listen(0, '127.0.0.1', r));
    relay.route = (route) => {
      const url = new URL(route.request().url());
      return isPost(route) ? route.continue({ url: `http://127.0.0.1:${server.address().port}${url.pathname}${url.search}` }) : route.continue();
    };
    relay.close = () => (server.closeAllConnections(), server.close());
    return relay;
  };

  // 34 Think harder stores no question of its own: it answers the last one again. Its connection is cut in the middle
  // of the reply, with the first try to pick it up again, then once more before the page got a word of it.
  const thinkHarderDropped = async () => {
    const tid = await thread('ag_fraud');
    const w = await open(tid);
    const relay = await startRelay();
    const QUESTION = `${HELP} (hold 10 seconds)`;
    await w.say(QUESTION);
    const first = await over(tid);
    const again = async (drop) => {
      const [before, posts] = [(await last(tid))?.id, w.count.posts];
      await drop();
      const offered = await seen(w.retry, 6_000);
      if (offered) await w.press(w.retry);
      const done = await waitFor(async () => { const m = await last(tid); return m?.role === 'assistant' && m.id !== before && !m.running && !!m.content; }, 60_000);
      const text = (await last(tid))?.content ?? '';
      const shown = await waitFor(async () => (await w.send.isVisible()) && (await w.times(QUESTION)) === 1, 20_000);
      return { offered, done, shown, posts: w.count.posts - posts, questions: await asked(tid), replies: (await stored(tid)).length - (await asked(tid)), hasText: !!text, failed: await w.notSent.count() };
    };
    await w.send.waitFor({ timeout: 30_000 }).catch(() => undefined);
    await w.page.route(MESSAGES, relay.route);
    const middle = await again(async () => {
      await w.say('Think harder');
      await running(tid);
      await pause(2_000);
      let tries = 0;
      await w.page.route(FOLLOW, (route) => (isGet(route) && tries++ === 0 ? route.abort('connectionreset') : route.continue()));
      relay.cut();
    });
    await w.page.unroute(MESSAGES);
    await w.page.unroute(FOLLOW);
    let dropNext = true;
    await w.page.route(MESSAGES, async (route) => {
      if (!isPost(route) || !dropNext) return route.continue();
      dropNext = false;
      route.fetch().catch(() => undefined);
      await running(tid);
      return route.abort('connectionreset');
    });
    const early = await again(() => w.say('Think harder'));
    await w.page.screenshot({ path: join(shots, 'think-harder-dropped.png') });
    relay.close();
    await w.close();
    const once = (r) => !r.offered && r.done && r.shown && r.posts === 1 && r.questions === 1 && r.replies === 1 && r.hasText && r.failed === 0;
    check('34 Think harder whose connection drops, in the middle or before its first word, is followed to its end: no Retry, one more reply in place of the last, and the question once', first && once(middle) && once(early), { first, middle, early });
  };

  // 35 Stop pressed while Retry still reads what became of the message: the message never arrived and is not sent.
  const stopDuringRetry = async () => {
    const tid = await thread('ag_fraud');
    const w = await open(tid);
    let refuse = true;
    await w.page.route(MESSAGES, (route) => (isPost(route) && refuse ? route.abort('connectionreset') : route.continue()));
    await w.say(HELP);
    const offered = await seen(w.retry, 20_000);
    refuse = false;
    const held = [];
    let hold = true;
    await w.page.route(READ, (route) => (hold && isGet(route) ? void held.push(route) : route.continue()));
    await w.press(w.retry);
    const checking = await waitFor(() => held.length > 0, 10_000);
    const pressed = await w.press(w.stop);
    hold = false;
    for (const route of held) await route.continue().catch(() => undefined);
    await pause(4_000);
    const sent = w.count.posts - 1;
    const kept = await w.times(HELP);
    const offeredStill = await w.retry.count();
    const none = await asked(tid);
    await w.page.screenshot({ path: join(shots, 'stop-during-retry.png') });
    await w.press(w.retry);
    const answered = await over(tid);
    const once = await asked(tid);
    await w.close();
    check('35 Stop pressed while Retry reads the conversation sends nothing: the message stays with Retry, which then sends it once', offered && checking && pressed && sent === 0 && kept === 1 && offeredStill === 1 && none === 0 && answered && once === 1, { offered, checking, pressed, sent, kept, offeredStill, none, answered, once });
  };

  // 36 A message refused for a reply another page asked for is kept however the page's wait for that reply ends: its
  // connection drops for good, or a stop pressed on it is never confirmed.
  const refusedKept = async () => {
    const refusedThen = async (options, end) => {
      const tid = await thread('ag_fraud');
      const w = await open(tid, options);
      await w.log.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
      askElsewhere(tid, `${HELP} (hold 90 seconds)`);
      const runs = await running(tid);
      const letGo = await end.before(w);
      await w.say(NEXT);
      const refused = await seen(w.page.getByText('A reply is already being written in this conversation.'), 30_000);
      const joined = await seen(w.page.getByText('Still working'), 15_000);
      await end.after(w);
      const offered = await seen(w.retry, 20_000);
      const kept = await w.times(NEXT);
      const says = await w.notSent.innerText().catch(() => '');
      await w.page.screenshot({ path: join(shots, `refused-kept-${end.name}.png`) });
      const runsOn = (await last(tid))?.running === true;
      await letGo();
      const done = await over(tid, 120_000);
      await w.press(w.retry);
      const answered = done && (await waitFor(async () => (await asked(tid)) === 2 && (await last(tid))?.role === 'assistant' && !(await last(tid)).running, 60_000));
      await w.close();
      return { ok: runs && refused && joined && offered && kept === 1 && says.includes(end.words) && runsOn && answered, runs, refused, joined, offered, kept, says, runsOn, answered };
    };
    const droppedEnd = refusedThen({}, {
      name: 'dropped',
      words: 'The answer stopped part-way',
      before: async (w) => {
        await w.page.route(FOLLOW, (route) => (isGet(route) ? route.abort('connectionreset') : route.continue()));
        return () => w.page.unroute(FOLLOW);
      },
      after: () => pause(8_000),
    });
    const unconfirmedEnd = refusedThen({ clock: true }, {
      name: 'unconfirmed',
      words: 'Stop is not confirmed',
      before: async (w) => {
        await w.page.route(CANCEL, (route) => (isPost(route) ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { status: 'stopping' } }) }) : route.continue()));
        return () => w.page.unroute(CANCEL);
      },
      after: async (w) => {
        await w.press(w.stop);
        await w.passStopLimit();
      },
    });
    const [dropped, unconfirmed] = await Promise.all([droppedEnd, unconfirmedEnd]);
    check('36 a message refused because another reply was being written keeps its text and Retry when the page loses that reply or its stop is not confirmed, and says which', dropped.ok && unconfirmed.ok, { dropped, unconfirmed });
  };

  // 37 The answer to a Stop comes after its reply has ended and the next message was sent: that message's reply is not
  // this stop's to close. The browser holds the cancel and answers it as the service answers for an ended run.
  const lateStop = async () => {
    const tid = await thread('ag_fraud');
    const w = await open(tid);
    const held = [];
    await w.page.route(CANCEL, (route) => (isPost(route) ? void held.push(route) : route.continue()));
    await w.say(`${HELP} (hold 8 seconds)`);
    await running(tid);
    await w.press(w.stop);
    const first = await over(tid);
    const free = await seen(w.send, 20_000);
    await w.say(`${NEXT} (hold 15 seconds)`);
    const second = await waitFor(async () => (await asked(tid)) === 2 && (await last(tid))?.running === true, 30_000);
    await pause(1_500);
    const follows = w.count.follows;
    for (const route of held) await route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'run_finished', message: 'The run has already ended.', status: 409 } }) });
    await pause(3_000);
    const stillOn = await w.stop.isVisible();
    const joined = w.count.follows - follows;
    const done = await over(tid);
    const text = (await last(tid))?.content ?? '';
    const shown = !!text && (await seen(w.log.getByText(text, { exact: true }), 20_000));
    await w.close();
    check('37 the late answer to a Stop leaves the reply to the next message alone: its stream stays open and brings it whole', first && free && second && held.length === 1 && stillOn && joined === 0 && done && shown, { first, free, second, cancels: held.length, stillOn, joined, done, shown });
  };

  // 38 The reply a page has joined moves to another run whose stop was pressed elsewhere. The browser stands in for the
  // second run, as in step 22, under the first one's stream, so its stop is never confirmed.
  const movedToStopped = async () => {
    const tid = await thread('ag_fraud');
    askElsewhere(tid, `${HELP} (hold 75 seconds)`);
    const runs = await running(tid);
    const [real, taken] = [(await last(tid))?.runId, 'run_takenover'];
    const w = await open(tid, { clock: true });
    const firstFollow = [];
    let moved = false;
    await w.page.route(FOLLOW, (route) => {
      if (!isGet(route)) return route.continue();
      if (route.request().url().includes(`/runs/${taken}/`)) return route.continue({ url: route.request().url().replace(`/runs/${taken}/`, `/runs/${real}/`) });
      return void firstFollow.push(route);
    });
    await w.page.route(READ, async (route) => {
      if (!moved || !isGet(route)) return route.continue();
      const answer = await route.fetch();
      const body = await answer.json();
      for (const m of body.data?.messages ?? []) if (m.runId === real) Object.assign(m, { id: 'm_takenover', runId: taken, stopping: true });
      return route.fulfill({ response: answer, json: body });
    });
    await w.page.reload({ waitUntil: 'domcontentloaded' });
    const joined = await waitFor(() => firstFollow.length > 0, 45_000);
    moved = true;
    for (const route of firstFollow) await route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' }).catch(() => undefined);
    const waits = await seen(w.stopping, 15_000);
    await w.passStopLimit();
    const saysSo = await seen(w.page.getByText(NOT_CONFIRMED), 10_000);
    const free = await w.send.isVisible();
    const runsOn = (await last(tid))?.running === true;
    await w.close();
    await endReply(tid);
    check('38 a joined reply that moves to a run stopped elsewhere reads Stopping no longer than any other stop: then the page says it is not confirmed and offers Send', runs && joined && waits && saysSo && free && runsOn, { runs, joined, waits, saysSo, free, runsOn });
  };

  // 39 Two minutes in which the connection brings nothing at all, not even a keep-alive: the relay takes the message
  // and never answers. Retry finds the reply being written and shows that one.
  const twoSilentMinutes = async () => {
    const tid = await thread('ag_fraud');
    const w = await open(tid, { clock: true });
    const relay = await startRelay();
    relay.silent = true;
    await w.page.route(MESSAGES, relay.route);
    const QUIET = `${HELP} (hold 30 seconds)`;
    await w.say(QUIET);
    const runs = await running(tid);
    await w.page.clock.fastForward(121_000);
    const gaveUp = await seen(w.notSent.getByText('No reply after 2 minutes. The agent may be busy; send it again.'), 10_000);
    relay.silent = false;
    await w.press(w.retry);
    const joined = await seen(w.page.getByText('Still working'), 15_000);
    const runsOn = (await last(tid))?.running === true;
    const done = await over(tid);
    const text = (await last(tid))?.content ?? '';
    const shown = !!text && (await waitFor(async () => (await w.times(text)) === 1, 20_000));
    const questions = await w.times(QUIET);
    relay.close();
    await w.close();
    check('39 after two minutes without a word the page offers Retry, which joins the reply still being written: one message sent, the question and the reply once', runs && gaveUp && joined && runsOn && done && shown && questions === 1 && w.count.posts === 1 && (await asked(tid)) === 1, { runs, gaveUp, joined, runsOn, done, shown, questions, posts: w.count.posts, stored: await asked(tid) });
  };
  // The stack's first page and first reply can take longer than a step waits, so they are not a step's.
  const warm = await thread('ag_fraud');
  const first = await open(warm);
  await first.say(HELP);
  await over(warm, 120_000);
  await first.close();
  // Each step waits mostly for a held reply, so four go on side by side.
  await Promise.all([
    thinkHarderDropped().then(lateStop),
    stopDuringRetry().then(movedToStopped),
    refusedKept(),
    twoSilentMinutes(),
  ]);
}
