// uc-959 a test chat streams typed events and a turn can be stopped, ui layer:
// docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 6 to 9 and 11 to 39. Headless Chromium against the console
// with platform sign-in, on the scripted model. Maya's chat draws the turn's plan with its steps' states, a helper the
// agent asked with a link to that helper's own steps, and a divider where the conversation was handed to another agent.
// Stop on a running turn calls the run's cancel route once, however often it is pressed, and the reply ends stopped
// with no tool step after it. A page reloaded during a slow reply, or left and opened again, says the reply is still
// working and finishes it in place, and Stop still works there: a Stop the server refuses because the reply changed
// hands is asked again, and a person who leaves chat between two connections of that reply leaves none behind.
// Steps 16 to 22 are what goes wrong around such a reply: its connection keeps dropping, the server closes its stream,
// a second tab opens it, the cancel fails, the page is reloaded after Stop, it goes quiet for two minutes, and another
// run takes it over. Steps 23 to 30 are the page that sent the message: its connection drops during the reply or
// before the message arrives, Retry is refused because the reply is being written, a second tab did not know of it,
// the service itself is killed mid-reply and started again, and another run recovers a reply that read as ended.
// Steps 31 to 33 are a stop the server is slow to act on, one the run never confirms, and a message refused while the
// page reads the end of the reply before it. Steps 34 to 39 are in uc959_sent_message.mjs.
import { approvePublishRequest, asRole, check, chromium, consoleSignIn, evidenceDir, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer, request as httpRequest } from 'node:http';
import { join } from 'node:path';
import { MAYA, PASSWORD, PRIYA, agents, as } from '../../lib/workflow_ui.mjs';
import { sentMessageSteps } from './uc959_sent_message.mjs';

// UC_959_STEPS=rejoin runs steps 11 to 15 and 23 to 30 alone, to look at a reply joined again without the steps around them.
const REJOIN_ONLY = process.env.UC_959_STEPS === 'rejoin';
const SENT_ONLY = process.env.UC_959_STEPS === 'sent';
const SHOTS = evidenceDir('uc-959', 'ui');
mkdirSync(SHOTS, { recursive: true });
const armed = (p) => (p.catch(() => undefined), p);
const seen = (locator, ms = 30_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);
const waitFor = async (ready, ms) => {
  for (const end = Date.now() + ms; Date.now() < end; ) {
    if (await ready()) return true;
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
};
const MESSAGES = /\/v1\/threads\/[^/]+\/runs\/stream$/;
const CANCEL = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/cancel$/;
const FOLLOW = /\/v1\/threads\/[^/]+\/runs\/[^/]+\/events\?.*follow=true/;
const READ = /\/v1\/(chat\/)?threads\/[^/?]+$/;
const NOT_STOPPED = 'The reply could not be stopped. Try again.';
const DROPPED = 'The connection dropped before the reply finished. Reload the page to see how it ended.';
const STOPPED = /Stopped\. The answer above is what arrived before you stopped it\./;

await withUiStack(
  async (consoleUrl, stack) => {
    const M = await as(MAYA);
    const A = await as(PRIYA);
    // A token lasts 15 minutes, which this script can outlast: Maya signs in again when hers has run out.
    const call = async (path, init = {}, h = M) => {
      const ask = () => fetch(`${agents}${path}`, { ...init, headers: { ...h, ...(init.headers ?? {}) } });
      let r = await ask();
      if (r.status === 401 && h === M) {
        Object.assign(M, await as(MAYA));
        r = await ask();
      }
      return { status: r.status, body: await r.json().catch(() => ({})) };
    };
    const thread = async (agentId) => {
      const r = await call('/v1/chat/threads', { method: 'POST', body: JSON.stringify(agentId ? { agentId, kbIds: [] } : { kbIds: [] }) });
      if (!r.body.data?.id) throw new Error(`setup: chat thread was not created (${r.status})`);
      return r.body.data.id;
    };
    // The team's default agent asks any specialist, so step 7's question reaches the disputes agent as a helper.
    const def = await call('/v1/chat/default-agent', { method: 'PUT', body: JSON.stringify({ agentId: 'ag_branch' }) }, A);
    if (def.status !== 200) throw new Error(`setup: the default agent was not set (${def.status})`);

    const browser = await chromium.launch();
    const errors = [];
    const sentSteps = () => sentMessageSteps({ browser, consoleUrl, call, thread, errors, shots: SHOTS });
    try {
      if (SENT_ONLY) return await sentSteps();
      const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await page.setViewportSize({ width: 1440, height: 1000 });
      const box = page.getByRole('textbox', { name: 'Message' });
      const say = async (tid, text) => {
        await page.goto(`${consoleUrl}/chat/${tid}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await box.waitFor({ timeout: 120_000 });
        await box.fill(text);
        const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 180_000 }));
        await page.getByRole('button', { name: 'Send', exact: true }).click();
        return sent;
      };
      const last = async (tid) => (await call(`/v1/chat/threads/${tid}`)).body.data?.messages?.at(-1);

      const cancels = [];
      page.on('request', (r) => r.method() === 'POST' && CANCEL.test(r.url()) && cancels.push(r.url()));
      const stop = page.getByRole('button', { name: 'Stop' });
      const stopping = page.getByRole('button', { name: 'Stopping…' });
      if (!REJOIN_ONLY) {
        // 6 The plan: an automatic-mode write plans first, and the plan is drawn with each step's state.
        const fraud = await thread('ag_fraud');
        await replyDone(await say(fraud, 'Hold wire W-48213 please'), 120_000);
        const plan = page.locator('[data-testid="widget"][data-shape="steps"]');
        const planShown = await seen(plan, 60_000);
        // Each step's icon is named after its state.
        const statesOf = () => plan.locator('li').evaluateAll((steps) => steps.map((li) => li.querySelector('svg[aria-label]')?.getAttribute('aria-label') ?? ''));
        const states = planShown ? await statesOf() : [];
        const mode = await page.getByTestId('turn-mode').last().getAttribute('data-mode').catch(() => null);
        await page.screenshot({ path: join(SHOTS, 'plan.png') });
        await page.reload({ waitUntil: 'domcontentloaded' });
        const planKept = (await seen(plan, 60_000)) && (await plan.count()) === 1 && (await statesOf()).join() === states.join();
        check(
          // The mode badge is not checked: a turn whose first write was refused until it planned is named direct.
          '6 the turn shows its plan, each step with its state, and it survives a reload',
          planShown && planKept && states.length > 1 && states.every(Boolean),
          { planShown, planKept, mode, states, turn: (await last(fraud))?.turn },
        );

        // 7 A helper: the reply names the agent asked and links to its own steps, which open for a reader who may view it.
        const asked = await thread();
        await replyDone(await say(asked, 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}'), 120_000);
        // The helper's block opens like any step, and its link sits at the top of what it shows.
        await page.getByRole('button', { name: /Asked Card Dispute Resolver/ }).last().click({ timeout: 60_000 }).catch(() => undefined);
        const link = page.getByTestId('helper-steps').last();
        const linked = await seen(link, 60_000);
        const href = linked ? await link.getAttribute('href') : null;
        await page.screenshot({ path: join(SHOTS, 'helper.png') });
        let traceOpens = false;
        if (href) {
          await link.click();
          const arrived = await page.waitForURL((u) => u.pathname === href, { timeout: 60_000 }).then(() => true, () => false);
          traceOpens = arrived && !(await seen(page.getByText(/not found|could not load/i), 5_000)) && (await seen(page.getByText(/Card Dispute Resolver/), 30_000));
        }
        check('7 a helper the agent asked links to its own steps, and the link opens them', linked && /\/chat\/[^/]+\/runs\/[^/]+$/.test(href ?? '') && traceOpens, { linked, href, traceOpens, turn: (await last(asked))?.turn, content: (await last(asked))?.content?.slice(0, 200) });

        // 8 A hand-over: a divider names the agent the conversation moved to, and the reply after it is that agent's.
        const read = (await call('/v1/agents/ag_branch/spec', {}, A)).body.data;
        const spec = { ...read.spec, loop: { kind: 'swarm' }, agents: [{ id: 'ag_dispute', use: 'handoff' }] };
        const put = await call('/v1/agents/ag_branch/spec', { method: 'PUT', body: JSON.stringify({ spec, baseVersion: read.version, baseDigest: read.digest }) }, A);
        if (put.status !== 200) throw new Error(`setup: the swarm spec was refused (${put.status} ${JSON.stringify(put.body).slice(0, 300)})`);
        // A chat runs the agent's published version, so the swarm spec is published before the hand-over is asked.
        const version = put.body.data?.version;
        const req = await call('/v1/agents/ag_branch/publish-requests', { method: 'POST', body: JSON.stringify({ version, note: 'uc-959' }) }, A);
        if (req.status >= 300) throw new Error(`setup: publishing the swarm spec was refused (${req.status} ${JSON.stringify(req.body).slice(0, 300)})`);
        await approvePublishRequest(req.body.data, await asRole('approver', 'team_ops'));
        const handed = await thread('ag_branch');
        await replyDone(await say(handed, 'call hand_over {"agentId": "ag_dispute", "message": "Dispute a card charge for C-1042"}'), 120_000);
        const divider = page.getByTestId('handoff-divider').last();
        const dividerText = (await seen(divider, 60_000)) ? await divider.innerText() : '';
        const byline = await page.getByTestId('reply-agent').last().innerText().catch(() => '');
        await page.screenshot({ path: join(SHOTS, 'handover.png') });
        check('8 a divider names the agent the conversation was handed to, and its reply is credited to it', /Handed over to Card Dispute Resolver/.test(dividerText) && /Card Dispute Resolver/.test(byline), { dividerText, byline, turn: (await last(handed))?.turn, agent: (await last(handed))?.agentName });

        // 9 Stop: the model call is held, Stop is pressed twice, and the run is cancelled once with no tool step after it.
        const stoppable = await thread('ag_fraud');
        const sent = say(stoppable, 'Hold wire W-48213 please (hold 8 seconds)');
        // Pressed as soon as Stop shows, often before the first frame names the run: that press is kept and sent then.
        await stop.waitFor({ timeout: 60_000 });
        await stop.click();
        // The press shows at once: the stopped frame can take seconds, and a page still reading "Replying" gets pressed again.
        const pressShown = (await seen(stopping, 1_000)) && (await stopping.isDisabled().catch(() => false)) && /Stopping…/.test(await page.getByTestId('running-line').innerText().catch(() => ''));
        await stop.click({ timeout: 2_000 }).catch(() => undefined);
        await replyDone(await sent, 120_000);
        const notice = await seen(page.getByText(/Stopped\. The answer above is what arrived before you stopped it\./), 30_000);
        const stored = await last(stoppable);
        const tools = (stored?.parts ?? []).filter((p) => p.type === 'tool' || p.type === 'tool_call');
        await page.screenshot({ path: join(SHOTS, 'stopped.png') });
        check('9 two presses of Stop cancel the run once, the button reads Stopping at once, the reply ends stopped, and no tool step runs after it', pressShown && cancels.length === 1 && notice && stored?.stopped === true && tools.length === 0 && !(stored?.toolCalls?.length), {
          pressShown,
          cancels: cancels.length,
          notice,
          stopped: stored?.stopped,
          tools: tools.length,
          toolCalls: stored?.toolCalls?.length ?? 0,
        });
      }

      // 11 to 13: the model call is held long enough to load the page again while the reply runs.
      // Alone, step 11 would be the stack's first reply, which can take longer to start than its hold lasts.
      if (REJOIN_ONLY) await replyDone(await say(await thread('ag_fraud'), 'What can you help me with?'), 180_000);
      const sends = [];
      page.on('request', (r) => r.method() === 'POST' && MESSAGES.test(r.url()) && sends.push(r.url()));
      const talk = page.getByRole('log');
      const working = page.getByText('Still working');
      // A stop takes effect at the turn's next call: the wire hold has a tool call after the held one, the question none.
      const WIRE = 'Hold wire W-48213 please';
      const begin = async (seconds, ask = 'What can you help me with?') => {
        const tid = await thread('ag_fraud');
        say(tid, `${ask} (hold ${seconds} seconds)`).catch(() => undefined);
        // The run is stored once the service names it, so the reload finds a reply that is running.
        const running = await waitFor(async () => (await last(tid))?.running === true, 30_000);
        return { tid, running };
      };
      // The reply as its reader sees it at the end: its stored text once, no failure, and no page load after `marked`.
      const mark = () => page.evaluate(() => void (window.sameLoad = true));
      const ended = async (tid) => {
        const done = await waitFor(async () => { const m = await last(tid); return m?.role === 'assistant' && !m.running && !!m.content; }, 120_000);
        const content = (await last(tid))?.content ?? '';
        const text = talk.getByText(content, { exact: true });
        const shown = !!content && (await seen(text, 30_000));
        await working.waitFor({ state: 'hidden', timeout: 30_000 }).catch(() => undefined);
        return {
          done,
          content,
          shown,
          times: content ? await text.count() : 0,
          stillWorking: await working.count(),
          failed: (await page.getByTestId('send-failed').count()) + (await page.getByTestId('reply-error').count()),
          sameLoad: await page.evaluate(() => window.sameLoad === true),
        };
      };
      const whole = (e) => e.done && e.shown && e.times === 1 && e.stillWorking === 0 && e.failed === 0 && e.sameLoad;

      // 11 Reload: the page says the reply is still working, then the same reply arrives without another load or send.
      const slow = await begin(30);
      // The reply as the conversation read names it right before the reload, kept beside the screenshots.
      writeFileSync(join(SHOTS, 'before-reload.json'), JSON.stringify((await last(slow.tid)) ?? null, null, 2));
      await page.reload({ waitUntil: 'domcontentloaded' });
      const saysWorking = await seen(working, 25_000);
      await mark();
      await page.screenshot({ path: join(SHOTS, 'still-working.png') });
      const afterReload = await ended(slow.tid);
      await page.screenshot({ path: join(SHOTS, 'finished-after-reload.png') });
      check('11 a page reloaded during a reply says it is still working, then shows the whole reply once, with one message sent', slow.running && saysWorking && whole(afterReload) && sends.length === 1, { running: slow.running, saysWorking, ...afterReload, sends: sends.length });

      // 12 Stop after a reload: the page learnt the run from the conversation, so one press cancels it.
      cancels.length = 0;
      const halted = await begin(30, WIRE);
      await page.reload({ waitUntil: 'domcontentloaded' });
      const workingAgain = await seen(working, 45_000);
      await stop.click({ timeout: 10_000 }).catch(() => undefined);
      // The reply ends stopped once the held call returns.
      const stoppedNotice = await seen(page.getByText(STOPPED), 90_000);
      const haltedReply = await last(halted.tid);
      check('12 Stop works on a reply the page rejoined after a reload: one cancel, and the reply ends stopped', halted.running && workingAgain && cancels.length === 1 && stoppedNotice && haltedReply?.stopped === true && !haltedReply.running, { running: halted.running, workingAgain, cancels: cancels.length, stoppedNotice, stopped: haltedReply?.stopped });

      // 13 Leaving chat closes the reply's stream; coming back inside the app rejoins it.
      sends.length = 0;
      const left = await begin(30);
      const sinceLeft = { follows: 0, reads: 0 };
      let back = false;
      const afterReturn13 = (r) => back && r.method() === 'GET' && (FOLLOW.test(r.url()) ? sinceLeft.follows++ : READ.test(r.url()) && sinceLeft.reads++);
      page.on('request', afterReturn13);
      await mark();
      // She has left once the page has closed the stream of the reply she sent, which it does just after it leaves chat.
      const streamClosed = armed(page.waitForEvent('requestfailed', { predicate: (r) => r.method() === 'POST' && MESSAGES.test(r.url()), timeout: 30_000 }));
      await page.locator('a[href="/work/connections"]').first().click();
      await page.waitForURL((u) => u.pathname === '/work/connections', { timeout: 20_000 });
      const leftChat = await Promise.race([streamClosed.then(() => true, () => false), new Promise((r) => setTimeout(() => r(false), 10_000))]);
      back = true;
      await page.goBack();
      await page.waitForURL((u) => u.pathname === `/chat/${left.tid}`, { timeout: 20_000 });
      // What the page and the service each say at the moment she is back, for a run where the line never shows.
      await page.screenshot({ path: join(SHOTS, 'back-in-chat.png') });
      const atReturn = await last(left.tid);
      const lineBack = await page.getByTestId('running-line').innerText({ timeout: 1_000 }).catch(() => '');
      const workingBack = await seen(working, 20_000);
      const requestsBack = { ...sinceLeft };
      const afterReturn = await ended(left.tid);
      page.off('request', afterReturn13);
      check('13 a person who leaves chat during a reply and comes back sees it still working, then the whole reply once', left.running && workingBack && whole(afterReturn) && sends.length === 1, {
        running: left.running,
        workingBack,
        ...afterReturn,
        sends: sends.length,
        atReturn: { running: atReturn?.running === true, runId: atReturn?.runId ?? null, content: atReturn?.content ?? null },
        leftChat,
        lineBack,
        followsWhileWaiting: requestsBack.follows,
        readsWhileWaiting: requestsBack.reads,
        followsInAll: sinceLeft.follows,
      });
      // 14 and 15 leave their replies held: each is stopped at the end, so none runs on behind the steps after it.
      const endReply = async (tid) => {
        const m = await last(tid);
        if (m?.running && m.runId) await call(`/v1/threads/${tid}/runs/${m.runId}/cancel`, { method: 'POST' });
      };

      // 14 A refused Stop: the first cancel is answered as the service answers when the run it names is no longer the
      // one writing the reply. The press is kept, and the run the conversation names as running is asked to stop.
      cancels.length = 0;
      const refused = await begin(30, WIRE);
      await page.reload({ waitUntil: 'domcontentloaded' });
      // The line beside Stop says the page is on the reply again.
      const rejoined = await seen(page.getByTestId('running-line'), 45_000);
      let refusals = 0;
      let keptStopping = false;
      await page.route(CANCEL, async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        if (refusals++ === 0) return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'run_finished', message: 'The run has already ended.', status: 409 } }) });
        // Read while the second cancel is held here, so the reply cannot have ended stopped yet.
        keptStopping = await stopping.isVisible().catch(() => false);
        await route.continue().catch(() => undefined);
      });
      await stop.click({ timeout: 10_000 }).catch(() => undefined);
      if (!(await waitFor(() => cancels.length > 1, 15_000))) keptStopping = await stopping.isVisible().catch(() => false);
      const refusedNotice = await seen(page.getByText(STOPPED), 90_000);
      const refusedReply = await last(refused.tid);
      // A run that had already ended is no failed stop: nothing is told to her.
      const toldRefusal = await page.getByText(NOT_STOPPED).count();
      await page.screenshot({ path: join(SHOTS, 'stop-refused.png') });
      await page.unroute(CANCEL);
      check('14 a Stop refused with 409 on a rejoined reply is kept: the button still reads Stopping, nothing says the stop failed, a second cancel is sent, and the reply ends stopped', refused.running && rejoined && cancels.length === 2 && keptStopping && toldRefusal === 0 && refusedNotice && refusedReply?.stopped === true && !refusedReply.running, {
        running: refused.running,
        rejoined,
        cancels: cancels.length,
        keptStopping,
        toldRefusal,
        refusedNotice,
        stopped: refusedReply?.stopped,
        stillRunning: refusedReply?.running === true,
      });
      await endReply(refused.tid);

      // 15 Leaving between two connections. The follow is answered with a stream that closes with no last frame, so the
      // page reads the conversation and, finding the reply still running, pauses a second before it follows again.
      const follows = [];
      const heldFollows = [];
      const heldReads = [];
      const open = new Set();
      const closed = (r) => open.delete(r);
      let emptyFollows = Infinity;
      let holdReads = false;
      page.on('requestfailed', closed);
      await page.route(FOLLOW, (route) => {
        if (route.request().method() !== 'GET') return route.continue();
        follows.push(route.request());
        if (follows.length <= emptyFollows) return route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' });
        // Left unanswered: the page closes a connection it still owns when the person leaves, and it is counted then.
        open.add(route.request());
        heldFollows.push(route);
      });
      await page.route(READ, (route) => (holdReads && follows.length > 0 && route.request().method() === 'GET' ? void heldReads.push(route) : route.continue()));
      const leaveChat = async () => {
        await page.locator('a[href="/work/connections"]').first().click();
        await page.waitForURL((u) => u.pathname === '/work/connections', { timeout: 20_000 });
        await box.waitFor({ state: 'detached', timeout: 20_000 });
        // The chat page closes its replies from a timer it sets as it goes; these are queued behind that one.
        await page.evaluate(() => new Promise((r) => setTimeout(() => setTimeout(r, 0), 0)));
      };

      // During the read: the conversation read is held, she leaves, and the read is answered afterwards.
      const reading = await begin(60);
      holdReads = true;
      await page.reload({ waitUntil: 'domcontentloaded' });
      const readHeld = await waitFor(() => heldReads.length > 0, 45_000);
      await leaveChat();
      const before = follows.length;
      holdReads = false;
      for (const route of heldReads.splice(0)) await route.continue().catch(() => undefined);
      const afterRead = (await waitFor(() => follows.length > before, 5_000)) ? follows.length - before : 0;
      const readingStill = (await last(reading.tid))?.running === true;

      // During the pause: the read is answered at once and she leaves within the second after it. A page slower than
      // that has opened its next connection before she is gone, which says nothing about the pause: tried again.
      let pausing;
      let paused = false;
      let leftInPause = false;
      let leftAfterMs = 0;
      let followsInPause = 0;
      emptyFollows = 1;
      for (let go = 0; go < 3 && !leftInPause; go++) {
        if (pausing) await endReply(pausing.tid);
        pausing = await begin(60);
        follows.length = 0;
        const reread = armed(page.waitForResponse((r) => r.request().method() === 'GET' && READ.test(r.url()) && follows.length > 0, { timeout: 45_000 }));
        await page.reload({ waitUntil: 'domcontentloaded' });
        paused = await reread.then((r) => r.finished().then(() => true), () => false);
        const readAt = Date.now();
        await leaveChat();
        leftAfterMs = Date.now() - readAt;
        leftInPause = follows.length === 1;
        // One trip through the network, so a request the page made as she left has been seen here.
        await page.evaluate(() => fetch(window.location.href).then(() => undefined, () => undefined));
        followsInPause = (await waitFor(() => follows.length > 1, 3_000)) ? follows.length - 1 : 0;
      }
      await waitFor(() => open.size === 0, 5_000);
      const leftOpen = open.size;
      const pausingStill = (await last(pausing.tid))?.running === true;

      for (const route of heldFollows.splice(0)) await route.abort().catch(() => undefined);
      await page.unroute(FOLLOW);
      await page.unroute(READ);
      page.off('requestfailed', closed);
      check('15 a person who leaves chat while a rejoined reply is between two connections leaves no follow behind: none after the conversation read, none open after the pause', reading.running && readHeld && readingStill && afterRead === 0 && pausing.running && paused && leftInPause && followsInPause === 0 && pausingStill && leftOpen === 0, {
        running: reading.running && pausing.running,
        readHeld,
        followsAfterRead: afterRead,
        paused,
        leftInPause,
        leftAfterMs,
        followsInPause,
        leftOpen,
        stillRunning: readingStill && pausingStill,
      });
      await endReply(reading.tid);
      await endReply(pausing.tid);

      if (!REJOIN_ONLY) {
        // 16 to 22: each holds its own reply, takes its routes away at its end, and leaves no reply running behind it.
        const line = page.getByTestId('running-line');
        const afterOf = (request) => Number(new URL(request.url()).searchParams.get('after'));
        const reloadOnto = async (seconds, ask) => {
          const held = await begin(seconds, ask);
          await page.reload({ waitUntil: 'domcontentloaded' });
          return { ...held, joined: await seen(line, 45_000) };
        };

        // 16 A connection that keeps dropping: every follow fails as it does with the network gone. The page tries three
        // times more, a little longer apart each time, then stops saying the reply is being written and says it stopped part-way.
        const drops = [];
        await page.route(FOLLOW, (route) => (route.request().method() === 'GET' ? (drops.push(route.request()), route.abort('connectionreset')) : route.continue()));
        const dropping = await begin(40);
        await page.reload({ waitUntil: 'domcontentloaded' });
        const saidWorking = await seen(working, 25_000);
        const gaveUp = await seen(page.getByText('The answer stopped part-way'), 30_000);
        const tries = drops.length;
        const triedOn = await waitFor(() => drops.length > tries, 5_000);
        const droppedReply = await last(dropping.tid);
        const told = {
          why: await page.getByText(DROPPED).count(),
          shown: await page.getByTestId('reply-error').last().innerText().catch(() => ''),
          retry: await talk.getByRole('button', { name: 'Retry' }).count(),
          sendAgain: (await page.getByTestId('send-failed').count()) + (await page.getByText(/send it again/i).count()),
          stillWorking: await working.count(),
          stop: await stop.count(),
        };
        await page.screenshot({ path: join(SHOTS, 'connection-dropped.png') });
        await page.unroute(FOLLOW);
        check('16 a rejoined reply whose connection keeps dropping is tried three times more, then the page stops saying it is working and says the answer stopped part-way, with nothing offered to send or run again', dropping.running && saidWorking && gaveUp && tries === 4 && !triedOn && droppedReply?.running === true && told.why === 1 && told.retry === 0 && told.sendAgain === 0 && told.stillWorking === 0 && told.stop === 0, {
          running: dropping.running,
          saidWorking,
          gaveUp,
          follows: tries,
          triedOn,
          stillRunning: droppedReply?.running === true,
          ...told,
        });
        await endReply(dropping.tid);

        // 17 A stream the server closes while the reply runs. The first follow is answered with the frames the run has
        // logged so far and then closed, as a server that restarts mid-reply closes it; the four after it are closed with
        // no frame, more closes in a row than a dropped connection gets tries. Later ones reach the service.
        const closes = [];
        const closing = await begin(40);
        const closingRun = (await last(closing.tid))?.runId;
        // The run is stored before its first frame is, so the frames are read until there is one.
        let logged = '';
        let lastSeq = 0;
        await waitFor(async () => {
          logged = await fetch(`${agents}/v1/threads/${closing.tid}/runs/${closingRun}/events?after=0&follow=false`, { headers: M }).then((r) => r.text(), () => '');
          lastSeq = Math.max(0, ...[...logged.matchAll(/"seq":\s*(\d+)/g)].map((m) => Number(m[1])));
          return lastSeq > 0;
        }, 15_000);
        await page.route(FOLLOW, (route) => {
          if (route.request().method() !== 'GET') return route.continue();
          closes.push(afterOf(route.request()));
          if (closes.length > 5) return route.continue();
          return route.fulfill({ status: 200, contentType: 'text/event-stream', body: closes.length === 1 ? logged : '' });
        });
        await page.reload({ waitUntil: 'domcontentloaded' });
        const workingThrough = (await seen(working, 25_000)) && (await waitFor(() => closes.length > 5, 30_000)) && (await working.count()) === 1;
        await mark();
        const afterCloses = await ended(closing.tid);
        const afters = closes.slice(0, 6);
        // The reply has ended: a page opened on it now follows nothing.
        const followed = closes.length;
        await page.reload({ waitUntil: 'domcontentloaded' });
        const drawnAgain = await seen(talk.getByText(afterCloses.content, { exact: true }), 30_000);
        const followsEnded = (await waitFor(() => closes.length > followed, 4_000)) ? closes.length - followed : 0;
        await page.unroute(FOLLOW);
        check('17 a stream the server closes mid-reply, five times in a row, is joined again from the last frame read each time, and the reply ends whole, shown once; reloaded after its end, it is not followed', closing.running && lastSeq > 0 && workingThrough && afters[0] === 0 && afters.slice(1).every((a) => a === lastSeq) && whole(afterCloses) && drawnAgain && followsEnded === 0, {
          running: closing.running,
          lastSeq,
          workingThrough,
          afters,
          ...afterCloses,
          drawnAgain,
          followsEnded,
        });
        await endReply(closing.tid);

        // 18 Two tabs. The first sent the message and streams its reply; the second opens the conversation meanwhile and
        // joins the same reply. Rating the earlier answer has the first tab read the conversation mid-reply, which tells
        // it the reply is running: it is streaming that reply already and opens no second connection to it.
        sends.length = 0;
        const ownFollows = [];
        const countOwn = (r) => r.method() === 'GET' && FOLLOW.test(r.url()) && ownFollows.push(r.url());
        page.on('request', countOwn);
        const shared = await thread('ag_fraud');
        await replyDone(await say(shared, 'What can you help me with?'), 120_000);
        say(shared, 'What can you help me with? (hold 40 seconds)').catch(() => undefined);
        const sharedRunning = await waitFor(async () => (await last(shared))?.running === true, 30_000);
        const tab = await page.context().newPage();
        const tabFollows = [];
        const tabWrites = [];
        tab.on('request', (r) => {
          if (r.method() === 'GET' && FOLLOW.test(r.url())) tabFollows.push(afterOf(r));
          if (r.method() === 'POST' && /\/runs\b/.test(r.url())) tabWrites.push(`${r.method()} ${new URL(r.url()).pathname}`);
        });
        await tab.goto(`${consoleUrl}/chat/${shared}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const tabWorking = await seen(tab.getByText('Still working'), 25_000);
        let rated = false;
        const rating = (r) => r.method() === 'PATCH' && (rated = true);
        page.on('request', rating);
        const readAgain = armed(page.waitForResponse((r) => rated && r.request().method() === 'GET' && READ.test(r.url()), { timeout: 15_000 }));
        await page.getByRole('button', { name: 'Good answer' }).first().click({ timeout: 10_000 }).catch(() => undefined);
        const readMidReply = (await readAgain.then(() => true, () => false)) && (await last(shared))?.running === true;
        const sharedDone = await waitFor(async () => { const m = await last(shared); return m?.role === 'assistant' && !m.running && !!m.content; }, 120_000);
        const sharedText = (await last(shared))?.content ?? '';
        const answers = ((await call(`/v1/chat/threads/${shared}`)).body.data?.messages ?? []).filter((m) => m.role === 'assistant' && m.content === sharedText).length;
        const drawnOn = async (p) => {
          const text = p.getByRole('log').getByText(sharedText, { exact: true });
          const settledThere = await waitFor(async () => (await text.count()) === answers && (await p.getByTestId('running-line').count()) === 0, 30_000);
          return { settled: settledThere, times: await text.count(), failed: (await p.getByTestId('send-failed').count()) + (await p.getByTestId('reply-error').count()) };
        };
        const first = sharedText ? await drawnOn(page) : { settled: false };
        const second = sharedText ? await drawnOn(tab) : { settled: false };
        await tab.screenshot({ path: join(SHOTS, 'second-tab.png') });
        page.off('request', countOwn);
        page.off('request', rating);
        await tab.close();
        check('18 a second tab opened on a running reply follows it once from its first frame and sends nothing, the tab that sent it opens no follow though it reads the conversation mid-reply, and both show the whole reply', sharedRunning && tabWorking && readMidReply && sharedDone && first.settled && first.failed === 0 && second.settled && second.failed === 0 && ownFollows.length === 0 && tabFollows.length === 1 && tabFollows[0] === 0 && tabWrites.length === 0 && sends.length === 2, {
          running: sharedRunning,
          tabWorking,
          rated,
          readMidReply,
          done: sharedDone,
          answers,
          first,
          second,
          ownFollows: ownFollows.length,
          tabFollows,
          tabWrites,
          sends: sends.length,
        });
        await endReply(shared);

        // 19 A Stop the server fails: the first cancel is answered 500. The run goes on, so she is told and Stop is
        // offered again; the second press reaches the service.
        cancels.length = 0;
        const failing = await reloadOnto(40);
        let failures = 0;
        await page.route(CANCEL, (route) =>
          route.request().method() === 'POST' && failures++ === 0
            ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'internal', message: 'The run was not stopped.', status: 500 } }) })
            : route.continue(),
        );
        await stop.click({ timeout: 10_000 }).catch(() => undefined);
        const toldFailed = await seen(page.getByText(NOT_STOPPED), 15_000);
        const stopOnly = page.getByRole('button', { name: 'Stop', exact: true });
        const offeredAgain = (await seen(stopOnly, 5_000)) && (await stopOnly.isEnabled().catch(() => false));
        const lineAfter = await line.innerText().catch(() => '');
        const runsOn = (await last(failing.tid))?.stopping !== true && (await last(failing.tid))?.running === true;
        await page.screenshot({ path: join(SHOTS, 'stop-failed.png') });
        // Pressed once the message has slid in: one that comes to rest over the button takes the press.
        await page.waitForTimeout(800);
        await stopOnly.click({ timeout: 10_000 }).catch(() => undefined);
        const secondKept = (await seen(stopping, 5_000)) && (await waitFor(async () => (await last(failing.tid))?.stopping === true || (await last(failing.tid))?.stopped === true, 15_000));
        await page.unroute(CANCEL);
        check('19 a Stop whose cancel fails says the reply could not be stopped and offers Stop again, and the second press asks the service to stop the run', failing.running && failing.joined && toldFailed && offeredAgain && /Still working/.test(lineAfter) && runsOn && secondKept && cancels.length === 2, {
          running: failing.running,
          joined: failing.joined,
          toldFailed,
          offeredAgain,
          lineAfter,
          runsOn,
          secondKept,
          cancels: cancels.length,
        });

        // 20 Reloaded after Stop: the service has the stop and the run has not yet reached the call it ends at. The page
        // says so and asks for nothing more.
        cancels.length = 0;
        const stopped = await reloadOnto(45, WIRE);
        const cancelled = armed(page.waitForResponse((r) => r.request().method() === 'POST' && CANCEL.test(r.url()), { timeout: 15_000 }));
        await stop.click({ timeout: 10_000 }).catch(() => undefined);
        const accepted = await cancelled.then((r) => r.status(), () => 0);
        const stoppingStored = await waitFor(async () => { const m = await last(stopped.tid); return m?.running === true && m.stopping === true; }, 5_000);
        await page.reload({ waitUntil: 'domcontentloaded' });
        const saysStopping = await seen(line.filter({ hasText: 'Stopping…' }), 30_000);
        const pressable = await stop.isEnabled().catch(() => null);
        const runningThen = (await last(stopped.tid))?.running === true;
        await page.screenshot({ path: join(SHOTS, 'stopping-after-reload.png') });
        const askedAgain = await waitFor(() => cancels.length > 1, 3_000);
        const stoppedNow = await seen(page.getByText(STOPPED), 105_000);
        const stoppedReply = await last(stopped.tid);
        check('20 a page reloaded after Stop was pressed reads Stopping beside a disabled button while the reply still runs, sends no second cancel, and the reply ends stopped', stopped.running && stopped.joined && accepted === 200 && stoppingStored && saysStopping && pressable === false && runningThen && !askedAgain && cancels.length === 1 && stoppedNow && stoppedReply?.stopped === true, {
          running: stopped.running,
          joined: stopped.joined,
          accepted,
          stoppingStored,
          saysStopping,
          pressable,
          runningThen,
          cancels: cancels.length,
          stoppedNow,
          stopped: stoppedReply?.stopped,
        });
        await endReply(stopped.tid);

        // 21 Two silent minutes. A second signed-in window has its clock under the script's hand; its follow is left
        // unanswered, as a connection that stays open and carries nothing, and the clock is moved on two minutes.
        const window2 = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
        await window2.clock.install();
        const silent = [];
        const silentRoutes = [];
        let readsAfterJoin = 0;
        await window2.route(FOLLOW, (route) => {
          if (route.request().method() !== 'GET') return route.continue();
          silent.push(afterOf(route.request()));
          return silent.length === 1 ? void silentRoutes.push(route) : route.continue();
        });
        window2.on('request', (r) => r.method() === 'GET' && READ.test(r.url()) && silent.length > 0 && readsAfterJoin++);
        const quiet = await begin(40);
        await window2.goto(`${consoleUrl}/chat/${quiet.tid}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const line2 = window2.getByTestId('running-line');
        const joinedQuiet = (await seen(line2, 45_000)) && (await waitFor(() => silent.length === 1, 10_000));
        const readsBefore = readsAfterJoin;
        await window2.clock.fastForward(121_000);
        const joinedAgain = await waitFor(() => silent.length === 2, 15_000);
        const lineQuiet = await line2.innerText().catch(() => '');
        const offered = (await window2.getByTestId('send-failed').count()) + (await window2.getByText(/send it again/i).count());
        const runningQuiet = (await last(quiet.tid))?.running === true;
        const quietDone = await waitFor(async () => { const m = await last(quiet.tid); return m?.role === 'assistant' && !m.running && !!m.content; }, 120_000);
        const quietText = (await last(quiet.tid))?.content ?? '';
        const quietShown = window2.getByRole('log').getByText(quietText, { exact: true });
        const quietWhole = !!quietText && (await waitFor(async () => (await quietShown.count()) === 1 && (await line2.count()) === 0, 30_000));
        const quietFailed = (await window2.getByTestId('send-failed').count()) + (await window2.getByTestId('reply-error').count());
        for (const route of silentRoutes.splice(0)) await route.abort().catch(() => undefined);
        await window2.unroute(FOLLOW);
        await window2.context().close();
        check('21 a rejoined reply that says nothing for two minutes is looked up and followed again, still reads as working with nothing offered to send again, and ends whole', quiet.running && joinedQuiet && joinedAgain && readsAfterJoin > readsBefore && /Still working/.test(lineQuiet) && offered === 0 && runningQuiet && quietDone && quietWhole && quietFailed === 0, {
          running: quiet.running,
          joinedQuiet,
          joinedAgain,
          follows: silent,
          reads: readsAfterJoin - readsBefore,
          lineQuiet,
          offered,
          runningQuiet,
          quietDone,
          quietWhole,
          quietFailed,
        });
        await endReply(quiet.tid);

        // 22 Another run takes the reply over, as after its process died. No public route ends a process, so the browser
        // stands in for the service: the first run's stream closes with no last frame, the conversation then names the
        // reply under a second run, and what the page asks of that run goes to the one really writing the reply.
        const taken = 'run_takenover';
        const asked22 = [];
        const stops22 = [];
        const heldFirst = [];
        const moving = await begin(30, WIRE);
        const dead = (await last(moving.tid))?.runId;
        const runOf = (request) => request.url().match(/\/runs\/([^/]+)\//)[1];
        const real = (request) => request.url().replace(`/runs/${taken}/`, `/runs/${dead}/`);
        await page.route(FOLLOW, (route) => {
          if (route.request().method() !== 'GET') return route.continue();
          asked22.push([runOf(route.request()), afterOf(route.request())]);
          return runOf(route.request()) === taken ? route.continue({ url: real(route.request()) }) : void heldFirst.push(route);
        });
        await page.route(CANCEL, (route) => {
          if (route.request().method() !== 'POST') return route.continue();
          stops22.push(runOf(route.request()));
          if (stops22.at(-1) === taken) return route.continue({ url: real(route.request()) });
          // The stop named the run that died, so it reached nobody.
          return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { threadId: moving.tid, runId: dead, status: 'stopping' } }) });
        });
        let moved = false;
        await page.route(READ, async (route) => {
          if (!moved || route.request().method() !== 'GET') return route.continue();
          const answer = await route.fetch();
          const body = await answer.json();
          const messages = body.data?.messages ?? [];
          const at = messages.findIndex((m) => m.running && m.runId === dead);
          if (at >= 0) messages.splice(at, 1, { ...messages[at], running: null, stopped: true }, { ...messages[at], id: 'm_takenover', runId: taken });
          return route.fulfill({ response: answer, json: body });
        });
        await page.reload({ waitUntil: 'domcontentloaded' });
        const joinedFirst = (await seen(line, 45_000)) && (await waitFor(() => heldFirst.length > 0, 10_000));
        await stop.click({ timeout: 10_000 }).catch(() => undefined);
        await waitFor(() => stops22.length > 0, 10_000);
        moved = true;
        for (const route of heldFirst.splice(0)) await route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' });
        const secondAsked = await waitFor(() => stops22.length > 1 && asked22.length > 1, 15_000);
        const keptAcross = await stopping.isVisible().catch(() => false);
        const movedNotice = await seen(page.getByText(STOPPED), 90_000);
        const movedReply = await last(moving.tid);
        await page.screenshot({ path: join(SHOTS, 'taken-over.png') });
        await page.unroute(FOLLOW);
        await page.unroute(CANCEL);
        await page.unroute(READ);
        check('22 a joined reply another run takes over is followed there from its first frame, a Stop already pressed is asked of that run too, and the reply ends stopped', moving.running && joinedFirst && secondAsked && JSON.stringify(asked22) === JSON.stringify([[dead, 0], [taken, 0]]) && JSON.stringify(stops22) === JSON.stringify([dead, taken]) && keptAcross && movedNotice && movedReply?.stopped === true && !movedReply.running, {
          running: moving.running,
          joinedFirst,
          follows: asked22,
          cancels: stops22,
          keptAcross,
          movedNotice,
          stopped: movedReply?.stopped,
        });
        await endReply(moving.tid);
      }

      // 23 to 30: the page that sent the message. The browser's own offline switch drops its connection.
      const net = page.context();
      const LOST = page.getByText('The connection is lost. Waiting for it to come back…');
      const LOST_LINE = page.getByText('Connection lost', { exact: true });
      const notSent = page.getByTestId('send-failed');
      const retry = page.getByRole('button', { name: 'Retry', exact: true });
      const reads = [];
      page.on('requestfinished', (r) => r.method() === 'GET' && READ.test(r.url()) && reads.push(r.url()));
      const asked = async (tid) => ((await call(`/v1/chat/threads/${tid}`)).body.data?.messages ?? []).filter((m) => m.role === 'user').length;
      const HELP = 'What can you help me with?';

      // 23 Offline during the reply: the page says so and offers nothing, then joins the reply it lost. The switch refuses
      // new requests but leaves an open stream alone, so the message goes through a relay here that is cut with it.
      const relayed = new Set();
      const relay = createServer((req, res) => {
        const up = httpRequest(`${agents}${req.url}`, { method: req.method, headers: { ...req.headers, host: new URL(agents).host } }, (r) => (res.writeHead(r.statusCode, r.headers), r.pipe(res)));
        up.on('error', () => res.destroy());
        res.on('close', () => up.destroy());
        relayed.add(res);
        req.pipe(up);
      });
      await new Promise((r) => relay.listen(0, '127.0.0.1', r));
      const through = (method) => (route) => {
        const url = new URL(route.request().url());
        return route.request().method() === method ? route.continue({ url: `http://127.0.0.1:${relay.address().port}${url.pathname}${url.search}` }) : route.continue();
      };
      await page.route(MESSAGES, through('POST'));
      await page.route(FOLLOW, through('GET'));
      const cut = await begin(50);
      await mark();
      const sendsBefore = sends.length;
      await net.setOffline(true);
      const sentStreams = relayed.size;
      for (const res of relayed) res.destroy();
      relayed.clear();
      const saysLost = await seen(LOST, 5_000);
      await page.waitForTimeout(4_000);
      const offeredOffline = (await notSent.count()) + (await retry.count());
      await page.screenshot({ path: join(SHOTS, 'offline.png') });
      const stillOut = cut.running && (await last(cut.tid))?.running === true;
      const readsBefore = reads.length;
      await net.setOffline(false);
      const joinedBack = await seen(working, 15_000);
      const readsBack = reads.length - readsBefore;
      // The connection goes a second time, now under the joined reply and for longer than its three tries last.
      const followedAgain = await waitFor(() => relayed.size === 1, 5_000);
      await net.setOffline(true);
      for (const res of relayed) res.destroy();
      const saysLostAgain = await seen(LOST_LINE, 5_000);
      await page.waitForTimeout(9_000);
      const gaveUp = (await notSent.count()) + (await retry.count()) + (await page.getByTestId('reply-error').count());
      const stillOutAgain = (await last(cut.tid))?.running === true;
      await net.setOffline(false);
      const joinedAgain = await seen(working, 15_000);
      const afterCut = await ended(cut.tid);
      await page.unroute(MESSAGES);
      await page.unroute(FOLLOW);
      relay.close();
      const cutQuestions = await talk.getByText(`${HELP} (hold 50 seconds)`, { exact: true }).count();
      check('23 a page that loses its connection during the reply it asked for says so and offers no Retry, and once back reads the conversation once, joins the reply, waits out a second and longer loss the same way, and shows the reply whole, the question once', stillOut && sentStreams === 1 && followedAgain && saysLostAgain && gaveUp === 0 && stillOutAgain && joinedAgain && saysLost && offeredOffline === 0 && joinedBack && readsBack === 1 && whole(afterCut) && cutQuestions === 1 && sends.length === sendsBefore && (await asked(cut.tid)) === 1, {
        stillOut,
        cut: sentStreams,
        followedAgain,
        saysLostAgain,
        gaveUp,
        stillOutAgain,
        joinedAgain,
        saysLost,
        offeredOffline,
        joinedBack,
        readsBack,
        ...afterCut,
        questions: cutQuestions,
        sent: sends.length - sendsBefore,
      });

      // 24 Offline before the message leaves: nothing was stored, which only the read made once back can say.
      const unsent = await thread('ag_fraud');
      await page.goto(`${consoleUrl}/chat/${unsent}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await box.waitFor({ timeout: 120_000 });
      await page.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
      await mark();
      await box.fill(HELP);
      await net.setOffline(true);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const unsentLost = await seen(LOST, 5_000);
      await page.waitForTimeout(3_000);
      const unsentOffered = (await notSent.count()) + (await retry.count());
      await net.setOffline(false);
      const offeredBack = await seen(notSent.getByText('The connection dropped before the message arrived. Send it again.'), 15_000);
      const storedNone = (await asked(unsent)) === 0;
      await page.screenshot({ path: join(SHOTS, 'not-arrived.png') });
      await retry.click({ timeout: 5_000 }).catch(() => undefined);
      const afterRetry = await ended(unsent);
      const unsentQuestions = await talk.getByText(HELP, { exact: true }).count();
      check('24 a message sent with the connection gone is offered to send again only once the page is back and the conversation does not hold it, and Retry sends it once', unsentLost && unsentOffered === 0 && offeredBack && storedNone && whole(afterRetry) && unsentQuestions === 1 && (await asked(unsent)) === 1, {
        unsentLost,
        unsentOffered,
        offeredBack,
        storedNone,
        ...afterRetry,
        questions: unsentQuestions,
      });

      // 25 The message arrives though its connection drops, and the read that follows is answered from before it was
      // stored, so Retry is offered; the read Retry makes is still answered so, and the service refuses the message, a
      // reply to that very message being written.
      const twice = await thread('ag_fraud');
      await page.goto(`${consoleUrl}/chat/${twice}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await box.waitFor({ timeout: 120_000 });
      await page.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
      await mark();
      const REFUSED = `${HELP} (hold 40 seconds)`;
      const answers = [];
      let early = true;
      let passed = 0;
      await page.route(MESSAGES, async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        passed += 1;
        if (passed === 1) {
          route.fetch().catch(() => undefined);
          await waitFor(async () => (await last(twice))?.running === true, 30_000);
          return route.abort('connectionreset');
        }
        early = false;
        return route.continue();
      });
      const seeAnswer = (r) => r.request().method() === 'POST' && MESSAGES.test(r.url()) && answers.push(r.status());
      page.on('response', seeAnswer);
      await page.route(READ, async (route) => {
        if (!early || route.request().method() !== 'GET') return route.continue();
        const answer = await route.fetch();
        const body = await answer.json();
        if (body.data?.messages) body.data.messages = [];
        return route.fulfill({ response: answer, json: body });
      });
      await box.fill(REFUSED);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const offeredEarly = await seen(retry, 45_000);
      await retry.click({ timeout: 5_000 }).catch(() => undefined);
      const joinedOwn = await seen(working, 15_000);
      const ownStillRuns = (await last(twice))?.running === true;
      const refusedQuestions = await talk.getByText(REFUSED, { exact: true }).count();
      await page.screenshot({ path: join(SHOTS, 'retry-refused.png') });
      await page.unroute(MESSAGES);
      await page.unroute(READ);
      page.off('response', seeAnswer);
      const afterRefusal = await ended(twice);
      check('25 a Retry refused because the reply to that message is being written joins that reply, and the question shows once throughout', offeredEarly && answers.join() === '409' && joinedOwn && ownStillRuns && refusedQuestions === 1 && whole(afterRefusal) && (await talk.getByText(REFUSED, { exact: true }).count()) === 1 && (await asked(twice)) === 1, {
        offeredEarly,
        answers,
        joinedOwn,
        ownStillRuns,
        questions: refusedQuestions,
        ...afterRefusal,
      });

      // 26 A second tab opened before the first message was sent still shows an empty conversation. What is sent there
      // is refused, and that refusal has the tab read the conversation and join the reply it did not know of.
      const shared = await thread('ag_fraud');
      const other = await page.context().newPage();
      const otherReads = [];
      other.on('pageerror', (e) => errors.push(`second tab: ${e.message}`));
      other.on('requestfinished', (r) => r.method() === 'GET' && READ.test(r.url()) && otherReads.push(r.url()));
      const otherAnswers = [];
      other.on('response', (r) => r.request().method() === 'POST' && MESSAGES.test(r.url()) && otherAnswers.push(r.status()));
      await other.goto(`${consoleUrl}/chat/${shared}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const empty = other.getByText('No messages yet. Ask something below.');
      await empty.waitFor({ timeout: 120_000 });
      const FIRST = `${HELP} (hold 40 seconds)`;
      const SECOND = 'What do you need from me to hold a wire?';
      say(shared, FIRST).catch(() => undefined);
      const sharedRuns = await waitFor(async () => (await last(shared))?.running === true, 60_000);
      const stillEmpty = await empty.isVisible();
      const otherBox = other.getByRole('textbox', { name: 'Message' });
      const otherLog = other.getByRole('log');
      const readsFirst = otherReads.length;
      await otherBox.fill(SECOND);
      await other.getByRole('button', { name: 'Send', exact: true }).click();
      const otherJoined = (await seen(other.getByText('Still working'), 15_000)) && (await other.getByRole('button', { name: 'Stop' }).isVisible());
      const otherRead = otherReads.length - readsFirst;
      const otherToast = await seen(other.getByText('A reply is already being written in this conversation.'), 5_000);
      const otherRunning = (await last(shared))?.running === true;
      const firstShown = await otherLog.getByText(FIRST, { exact: true }).count();
      await other.screenshot({ path: join(SHOTS, 'second-tab-refused.png') });
      const otherOffered = await seen(other.getByTestId('send-failed').getByText('Another reply was being written when you sent it. Send it again.'), 90_000);
      const firstReply = (await last(shared))?.content ?? '';
      const firstReplyShown = firstReply ? await otherLog.getByText(firstReply, { exact: true }).count() : 0;
      await other.getByRole('button', { name: 'Retry', exact: true }).click({ timeout: 5_000 }).catch(() => undefined);
      const secondAnswered = await waitFor(async () => { const m = await last(shared); return (await asked(shared)) === 2 && m?.role === 'assistant' && !m.running && !!m.content; }, 90_000);
      const secondShown = (await seen(otherLog.getByText(SECOND, { exact: true }), 10_000)) ? await otherLog.getByText(SECOND, { exact: true }).count() : 0;
      await other.close();
      check('26 a message sent from a tab that did not know of the running reply is refused, and that tab then reads the conversation once, shows the reply with Stop, and offers the message again when it ends', sharedRuns && stillEmpty && otherAnswers[0] === 409 && otherJoined && otherRunning && otherRead === 1 && otherToast && firstShown === 1 && otherOffered && firstReplyShown === 1 && secondAnswered && secondShown === 1, {
        sharedRuns,
        stillEmpty,
        answers: otherAnswers,
        otherJoined,
        otherRunning,
        reads: otherRead,
        otherToast,
        firstShown,
        otherOffered,
        firstReplyShown,
        secondAnswered,
        secondShown,
      });

      // 27 The service dies mid-reply and is started again after the dead reply's lease has lapsed (15 seconds). Nothing
      // of the reply was written, so the page offers the question again instead of waiting for a reply nobody writes.
      const crashed = await begin(60);
      await mark();
      const crashedRun = (await last(crashed.tid))?.runId;
      await stack.crashAgents(20_000);
      const offeredAfter = await seen(notSent.getByText('The reply stopped before anything of it was written. Send it again.'), 40_000);
      const deadRunning = ((await call(`/v1/chat/threads/${crashed.tid}`)).body.data?.messages ?? []).some((m) => m.running);
      const deadStop = await call(`/v1/threads/${crashed.tid}/runs/${crashedRun}/cancel`, { method: 'POST' });
      const waitingOn = (await working.count()) + (await stop.count()) + (await stopping.count());
      const crashedOnce = await talk.getByText(`${HELP} (hold 60 seconds)`, { exact: true }).count();
      await page.screenshot({ path: join(SHOTS, 'service-restarted.png') });
      await page.reload({ waitUntil: 'domcontentloaded' });
      const reloadedBox = await box.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      await talk.getByText(`${HELP} (hold 60 seconds)`, { exact: true }).waitFor({ timeout: 60_000 });
      const waitingReloaded = (await working.count()) + (await stop.count()) + (await stopping.count());
      await mark();
      // While a reply reads as running there is no Send, only Stop.
      await box.fill(HELP);
      const sendable = await page.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 10_000 }).then(() => true, () => false);
      const nextAnswered = sendable ? await ended(crashed.tid) : { done: false };
      const goneStop = await call(`/v1/threads/${crashed.tid}/runs/${crashedRun}/cancel`, { method: 'POST' });
      check('27 a service killed mid-reply and started again leaves a chat that can be used: the page offers the question again and waits for nothing, also after a reload, and the next message is answered; a stop asked of the dead reply is kept for a run that recovers it, and refused once the next message was sent', crashed.running && offeredAfter && !deadRunning && deadStop.status === 200 && deadStop.body.data?.status === 'stopping' && goneStop.status === 409 && goneStop.body.error?.code === 'run_finished' && waitingOn === 0 && crashedOnce === 1 && reloadedBox && waitingReloaded === 0 && whole(nextAnswered), {
        running: crashed.running,
        offeredAfter,
        deadRunning,
        deadStop: [deadStop.status, deadStop.body.data?.status],
        goneStop: [goneStop.status, goneStop.body.error?.code],
        waitingOn,
        questions: crashedOnce,
        reloadedBox,
        waitingReloaded,
        sendable,
        ...nextAnswered,
      });
      await endReply(crashed.tid);

      // 28 A reply whose process died reads as ended until another run takes it over. The browser stands in for that
      // gap: the reads leave the running reply out, then name it again. The open page finds it without a reload.
      const gap = await begin(50);
      let inGap = true;
      let gapReads = 0;
      await page.route(READ, async (route) => {
        if (!inGap || route.request().method() !== 'GET') return route.continue();
        gapReads += 1;
        const answer = await route.fetch();
        const body = await answer.json();
        if (body.data?.messages) body.data.messages = body.data.messages.filter((m) => !m.running);
        return route.fulfill({ response: answer, json: body });
      });
      await page.reload({ waitUntil: 'domcontentloaded' });
      const gapQuestion = talk.getByText(`${HELP} (hold 50 seconds)`, { exact: true });
      await gapQuestion.waitFor({ timeout: 60_000 });
      await mark();
      const sendInGap = (await seen(page.getByRole('button', { name: 'Send', exact: true }), 5_000)) && (await working.count()) === 0;
      const lookedAgain = await waitFor(() => gapReads > 1, 10_000);
      inGap = false;
      const foundIt = await seen(working, 15_000);
      const gapRuns = (await last(gap.tid))?.running === true;
      const recoveredReply = await ended(gap.tid);
      await page.unroute(READ);
      check('28 an open page whose reply read as ended while no run wrote it shows the reply another run goes on with, without a reload', gap.running && sendInGap && lookedAgain && foundIt && gapRuns && whole(recoveredReply) && (await gapQuestion.count()) === 1, {
        running: gap.running,
        sendInGap,
        lookedAgain,
        foundIt,
        gapRuns,
        ...recoveredReply,
        questions: await gapQuestion.count(),
      });
      // 29 The service stores a message only after it has read the conversation's history and files, so a page back
      // online sooner reads that it never arrived. The reply is written and over by the time Retry is pressed.
      const late = await thread('ag_fraud');
      await page.goto(`${consoleUrl}/chat/${late}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await box.waitFor({ timeout: 120_000 });
      await page.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
      await mark();
      const answered = (tid) => waitFor(async () => { const m = await last(tid); return m?.role === 'assistant' && !m.running && !!m.content; }, 60_000);
      let notYet = true;
      let latePosts = 0;
      await page.route(MESSAGES, (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        latePosts += 1;
        if (latePosts > 1) return route.continue();
        route.fetch().catch(() => undefined);
        return route.abort('connectionreset');
      });
      await page.route(READ, async (route) => {
        if (!notYet || route.request().method() !== 'GET') return route.continue();
        const answer = await route.fetch();
        const body = await answer.json();
        if (body.data?.messages) body.data.messages = [];
        return route.fulfill({ response: answer, json: body });
      });
      await box.fill(HELP);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const offeredLate = await seen(notSent.getByText('The connection dropped before the message arrived. Send it again.'), 45_000);
      const lateDone = await answered(late);
      notYet = false;
      const lateReads = reads.length;
      await retry.click({ timeout: 5_000 }).catch(() => undefined);
      const readFirst = await waitFor(() => reads.length > lateReads, 10_000);
      const afterLate = await ended(late);
      await page.waitForTimeout(2_000);
      const lateQuestions = await talk.getByText(HELP, { exact: true }).count();
      await page.screenshot({ path: join(SHOTS, 'retry-reads-first.png') });
      await page.unroute(MESSAGES);
      await page.unroute(READ);
      check('29 Retry on a message that arrived after all reads the conversation first and shows its reply: the message is not sent again, and the question is shown and stored once', offeredLate && lateDone && readFirst && latePosts === 1 && whole(afterLate) && lateQuestions === 1 && (await asked(late)) === 1, {
        offeredLate,
        lateDone,
        readFirst,
        posts: latePosts,
        ...afterLate,
        questions: lateQuestions,
        stored: await asked(late),
      });

      // 30 Two minutes with no word of the reply on the page that sent the message, while the server's keep-alives go on
      // arriving, in a window whose clock the script moves on: three jumps of 70 seconds, with a wait for a
      // keep-alive between them.
      const window3 = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await window3.clock.install();
      const mute = await thread('ag_fraud');
      const MUTE = `${HELP} (hold 75 seconds)`;
      let mutePosts = 0;
      window3.on('request', (r) => (mutePosts += r.method() === 'POST' && MESSAGES.test(r.url()) ? 1 : 0));
      await window3.goto(`${consoleUrl}/chat/${mute}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box3 = window3.getByRole('textbox', { name: 'Message' });
      await box3.waitFor({ timeout: 120_000 });
      await box3.fill(MUTE);
      await window3.getByRole('button', { name: 'Send', exact: true }).click();
      const muteRuns = await waitFor(async () => (await last(mute))?.running === true, 30_000);
      await window3.waitForTimeout(2_000);
      await window3.clock.fastForward(70_000);
      // The service sends a keep-alive every 15 seconds.
      for (let jump = 0; jump < 2; jump += 1) {
        await window3.waitForTimeout(17_000);
        await window3.clock.fastForward(70_000);
      }
      await window3.waitForTimeout(2_000);
      const muteOffered = (await window3.getByTestId('send-failed').count()) + (await window3.getByRole('button', { name: 'Retry', exact: true }).count());
      const muteStop = await window3.getByRole('button', { name: 'Stop', exact: true }).count();
      const muteStillRuns = (await last(mute))?.running === true;
      await window3.screenshot({ path: join(SHOTS, 'quiet-sender.png') });
      const muteDone = await answered(mute);
      const log3 = window3.getByRole('log');
      const muteText = (await last(mute))?.content ?? '';
      const muteShown = !!muteText && (await waitFor(async () => (await log3.getByText(muteText, { exact: true }).count()) === 1, 30_000));
      const muteQuestions = await log3.getByText(MUTE, { exact: true }).count();
      const muteStored = await asked(mute);
      await window3.context().close();
      check('30 a reply that says nothing for two minutes while the server keeps its connection alive goes on in the page that asked for it, and arrives whole, with nothing offered to send again', muteRuns && muteOffered === 0 && muteStop === 1 && muteStillRuns && muteDone && muteShown && mutePosts === 1 && muteQuestions === 1 && muteStored === 1, {
        muteRuns,
        offered: muteOffered,
        stop: muteStop,
        muteStillRuns,
        muteDone,
        muteShown,
        posts: mutePosts,
        questions: muteQuestions,
        stored: muteStored,
      });
      // 31 Stop on the page's own reply whose model call goes on for 75 seconds more. Until the run has ended the service
      // refuses a new message and does not name the reply stopped, so the page offers Send and reads "Stopped." only
      // then, without a reload, and the next message is answered.
      cancels.length = 0;
      const send = page.getByRole('button', { name: 'Send', exact: true });
      const lingering = await thread('ag_fraud');
      await say(lingering, `${WIRE} (hold 75 seconds)`);
      await mark();
      const slowRuns = await waitFor(async () => (await last(lingering))?.running === true, 30_000);
      await stop.click({ timeout: 10_000 }).catch(() => undefined);
      const pressedAt = Date.now();
      const sendSeen = [];
      let over = false;
      const watching = (async () => {
        for (; !over; await page.waitForTimeout(100)) if (await send.isVisible().catch(() => false)) sendSeen.push(Date.now() - pressedAt);
      })();
      const slowEnded = await waitFor(async () => (await last(lingering))?.running !== true, 110_000);
      const endedAfter = Date.now() - pressedAt;
      const letGo = await seen(send, 5_000);
      const saysStopped = await seen(page.getByText(STOPPED), 5_000);
      over = true;
      await watching;
      // The conversation is read twice a second, so the end is known up to a second late.
      const tooEarly = sendSeen.filter((at) => at < endedAfter - 1_500);
      const stillStopping = await stopping.count();
      await box.fill('And how do I reach you?');
      await send.click({ timeout: 5_000 }).catch(() => undefined);
      const nextReply = await ended(lingering);
      check('31 a stopped reply whose model call goes on reads Stopping until its run has ended, then reads Stopped without a reload and the next message is answered', slowRuns && slowEnded && endedAfter > 60_000 && tooEarly.length === 0 && letGo && saysStopped && stillStopping === 0 && cancels.length === 1 && whole(nextReply), {
        slowRuns,
        slowEnded,
        endedAfter,
        tooEarly: tooEarly.slice(0, 3),
        letGo,
        saysStopped,
        stillStopping,
        cancels: cancels.length,
        ...nextReply,
      });

      // 32 A stop that reaches nobody: the browser answers the cancel itself, so the run goes on and its keep-alives go
      // on arriving. The page's clock is moved past the longest a reply may take, and the page stops waiting, in words.
      const window4 = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await window4.clock.install();
      const deaf = await thread('ag_fraud');
      await window4.route(CANCEL, (route) =>
        route.request().method() === 'POST'
          ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { threadId: deaf, runId: route.request().url().split('/').at(-2), status: 'stopping' } }) })
          : route.continue(),
      );
      await window4.goto(`${consoleUrl}/chat/${deaf}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box4 = window4.getByRole('textbox', { name: 'Message' });
      await box4.waitFor({ timeout: 120_000 });
      await box4.fill(`${HELP} (hold 90 seconds)`);
      await window4.getByRole('button', { name: 'Send', exact: true }).click();
      const deafRuns = await waitFor(async () => (await last(deaf))?.running === true, 30_000);
      const stopping4 = window4.getByRole('button', { name: 'Stopping…' });
      await window4.getByRole('button', { name: 'Stop', exact: true }).click({ timeout: 10_000 }).catch(() => undefined);
      const waits = await seen(stopping4, 5_000);
      await window4.clock.fastForward(70_000);
      await window4.waitForTimeout(17_000);
      const waitsOn = await stopping4.isVisible();
      await window4.clock.fastForward(70_000);
      const saysSo = await seen(window4.getByText('The reply has not confirmed that it stopped. Reload the page to see how it ended.'), 10_000);
      const sendBack = await window4.getByRole('button', { name: 'Send', exact: true }).isVisible();
      const leftStopping = (await stopping4.count()) === 0;
      const deafStillRuns = (await last(deaf))?.running === true;
      await window4.screenshot({ path: join(SHOTS, 'stop-not-confirmed.png') });
      // The run is stopped for real now and still waits for its model call: a message sent meanwhile is refused.
      await endReply(deaf);
      await box4.fill('And how do I reach you?');
      await window4.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 5_000 }).catch(() => undefined);
      const stillEnding = await seen(window4.getByText('The last reply is still ending.'), 10_000);
      const keptMessage = await seen(window4.getByText('And how do I reach you?', { exact: true }), 120_000);
      const keptRetry = await seen(window4.getByRole('button', { name: 'Retry', exact: true }), 120_000);
      await window4.context().close();
      check('32 a stop the run never confirms does not hold the page on Stopping: after two and a half minutes it says so in words and offers Send', deafRuns && waits && waitsOn && saysSo && sendBack && leftStopping && deafStillRuns && stillEnding && keptMessage && keptRetry, { deafRuns, waits, waitsOn, saysSo, sendBack, leftStopping, deafStillRuns, stillEnding, keptMessage, keptRetry });

      // 33 A message refused while the page still reads how the reply before it ended keeps its text and its Retry. The
      // browser holds that read back, and refuses the message itself, as the service refuses one sent too fast.
      const quick = await thread('ag_fraud');
      await say(quick, `${HELP} (hold 5 seconds)`);
      let holdRead = true;
      let release;
      const released = new Promise((resolve) => (release = resolve));
      let readsHeld = 0;
      await page.route(READ, async (route) => {
        if (holdRead && route.request().method() === 'GET') {
          readsHeld += 1;
          await released;
        }
        return route.continue().catch(() => undefined);
      });
      const endReadHeld = await waitFor(() => readsHeld > 0, 60_000);
      const sendDuringRead = await seen(send, 10_000);
      let refusedOnce = 0;
      await page.route(MESSAGES, (route) =>
        route.request().method() === 'POST' && refusedOnce++ === 0
          ? route.fulfill({ status: 429, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'rate_limited', message: 'Too many messages. Wait a moment.', status: 429 } }) })
          : route.continue(),
      );
      const TYPED = 'And what do you know about me?';
      await box.fill(TYPED);
      await send.click({ timeout: 5_000 }).catch(() => undefined);
      const toldRefused = await seen(page.getByText('Too many messages. Wait a moment.'), 10_000);
      holdRead = false;
      release();
      await page.waitForTimeout(4_000);
      const textKept = await talk.getByText(TYPED, { exact: true }).count();
      const retryKept = await retry.count();
      await retry.click({ timeout: 5_000 }).catch(() => undefined);
      const retried = await waitFor(async () => { const m = await last(quick); return m?.role === 'assistant' && !m.running && (await asked(quick)) === 2; }, 60_000);
      await page.unroute(MESSAGES);
      await page.unroute(READ);
      check('33 a message refused while the page still reads the end of the reply before it keeps its text and Retry, and Retry sends it', endReadHeld && sendDuringRead && toldRefused && textKept === 1 && retryKept === 1 && retried, { endReadHeld, sendDuringRead, toldRefused, textKept, retryKept, retried });

      await sentSteps();
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
