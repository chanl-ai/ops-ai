// uc-959 a test chat streams typed events and a turn can be stopped, ui layer:
// docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 6 to 9 and 11 to 22. Headless Chromium against the console
// with platform sign-in, on the scripted model. Maya's chat draws the turn's plan with its steps' states, a helper the
// agent asked with a link to that helper's own steps, and a divider where the conversation was handed to another agent.
// Stop on a running turn calls the run's cancel route once, however often it is pressed, and the reply ends stopped
// with no tool step after it. A page reloaded during a slow reply, or left and opened again, says the reply is still
// working and finishes it in place, and Stop still works there: a Stop the server refuses because the reply changed
// hands is asked again, and a person who leaves chat between two connections of that reply leaves none behind.
// Steps 16 to 22 are what goes wrong around such a reply: its connection keeps dropping, the server closes its stream,
// a second tab opens it, the cancel fails, the page is reloaded after Stop, it goes quiet for two minutes, and another
// run takes it over.
import { approvePublishRequest, asRole, check, chromium, consoleSignIn, evidenceDir, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { MAYA, PASSWORD, PRIYA, agents, as } from '../../lib/workflow_ui.mjs';

// UC_959_STEPS=rejoin runs steps 11 to 15 alone, to look at a reply joined again without the steps around them.
const REJOIN_ONLY = process.env.UC_959_STEPS === 'rejoin';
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
  async (consoleUrl) => {
    const M = await as(MAYA);
    const A = await as(PRIYA);
    const call = async (path, init = {}, h = M) => {
      const r = await fetch(`${agents}${path}`, { ...init, headers: { ...h, ...(init.headers ?? {}) } });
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
    try {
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
        const plan = page.locator('[data-kind="plan"]').last();
        const planShown = await seen(plan, 60_000);
        const states = planShown ? await plan.getByTestId('plan-step-status').allInnerTexts() : [];
        const mode = await page.getByTestId('turn-mode').last().getAttribute('data-mode').catch(() => null);
        await page.screenshot({ path: join(SHOTS, 'plan.png') });
        await page.reload({ waitUntil: 'domcontentloaded' });
        const planKept = await seen(page.locator('[data-kind="plan"]'), 60_000);
        check(
          // The mode badge is not checked: a turn whose first write was refused until it planned is named direct.
          '6 the turn shows its plan, each step with its state, and it survives a reload',
          planShown && planKept && states.length > 1 && states.some((s) => /done|now|doing|in progress/i.test(s)),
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
        check('16 a rejoined reply whose connection keeps dropping is tried three times more, then the page stops saying it is working and says the answer stopped part-way, with nothing offered to send or run again', dropping.running && saidWorking && gaveUp && tries === 4 && !triedOn && droppedReply?.running === true && told.retry === 0 && told.sendAgain === 0 && told.stillWorking === 0 && told.stop === 0, {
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
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
