// uc-959 a test chat streams typed events and a turn can be stopped, ui layer:
// docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 6 to 9, 11 to 14, 18, 20, 23, 27, 33 and 40 to 44. Headless
// Chromium against the console with platform sign-in, on the scripted model. Maya's chat draws the turn's plan with its
// steps' states, a helper the agent asked with a link to that helper's own steps, and a divider where the conversation
// was handed to another agent. Stop on a running turn calls the run's cancel route once, however often it is pressed,
// and the reply ends stopped with no tool step after it. A page reloaded during a slow reply, or left and opened again,
// says the reply is still working and finishes it in place, and Stop still works there, also when the server refuses
// the first one or the page is reloaded once more. A second tab sees the reply too; a page whose connection drops goes
// on with it once back; a message refused too early keeps its Retry; and the chat can be used after the service was
// killed mid-reply. The rare faults of a connection are in uc-1330.
// Steps 40 to 44, a plan step that waits for a person, are in uc959_waiting_steps.mjs.
// Steps 11 to 44 have a window each and wait mostly for a held reply, so they go on side by side. Step 27 kills the
// service they all use, so it comes last, alone.
import { approvePublishRequest, asRole, check, chromium, evidenceDir, finish, replyDone, stepFilter, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { CANCEL, FOLLOW, HELP, MESSAGES, READ, STOPPED, stoppedLine, WIRE, armed, chatReplies, isGet, isPost, refuseWith, seen, sideBySide, startRelay, waitFor, whole } from '../../lib/chat_replies.mjs';
import { PRIYA, as } from '../../lib/workflow_ui.mjs';
import { waitingSteps } from './uc959_waiting_steps.mjs';

const SHOTS = evidenceDir('uc-959', 'ui');
mkdirSync(SHOTS, { recursive: true });
// UC_959_STEPS=waiting runs steps 40 to 44 alone.
const STEPS = stepFilter('UC_959_STEPS');
const NOT_STOPPED = 'The reply could not be stopped. Try again.';
const LOST = 'The connection is lost. Waiting for it to come back…';

await withUiStack(
  async (consoleUrl, stack) => {
    const A = await as(PRIYA);
    const browser = await chromium.launch();
    const errors = [];
    const { call, thread, last, asked: questionsIn, over, running, endReply, open, warmUp } = await chatReplies({ browser, consoleUrl, errors });
    const shot = (page, name) => page.screenshot({ path: join(SHOTS, `${name}.png`) });
    // The team's default agent asks any specialist, so step 7's question reaches the disputes agent as a helper.
    const def = await call('/v1/chat/default-agent', { method: 'PUT', body: JSON.stringify({ agentId: 'ag_branch' }) }, A);
    if (def.status !== 200) throw new Error(`setup: the default agent was not set (${def.status})`);

    /** Steps 6 to 9, one after another in one window: what a reply shows, and Stop. */
    const readAndStop = async () => {
      const w = await open();
      const { page, askIn, cancels, stopping } = w;
      // While a stop is on its way the button reads "Stopping…"; this finds it in both states.
      const anyStop = page.getByRole('button', { name: 'Stop' });
      // 6 The plan: an automatic-mode write plans first, and the plan is drawn with each step's state.
      const fraud = await thread('ag_fraud');
      await replyDone(await askIn(fraud, 'Hold wire W-48213 please'), 120_000);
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
        '6 the turn shows its plan, each step with its state, the one that waits for an approval as waiting, and it survives a reload',
        planShown && planKept && states.length > 1 && states.every(Boolean) && states.includes('Waiting') && !states.includes('Failed'),
        { planShown, planKept, mode, states, turn: (await last(fraud))?.turn },
      );

      // 7 A helper: the reply names the agent asked and links to its own steps, which open for a reader who may view it.
      const asked = await thread();
      await replyDone(await askIn(asked, 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}'), 120_000);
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
      await replyDone(await askIn(handed, 'call hand_over {"agentId": "ag_dispute", "message": "Dispute a card charge for C-1042"}'), 120_000);
      const divider = page.getByTestId('handoff-divider').last();
      const dividerText = (await seen(divider, 60_000)) ? await divider.innerText() : '';
      const byline = await page.getByTestId('reply-agent').last().innerText().catch(() => '');
      await page.screenshot({ path: join(SHOTS, 'handover.png') });
      check('8 a divider names the agent the conversation was handed to, and its reply is credited to it', /Handed over to Card Dispute Resolver/.test(dividerText) && /Card Dispute Resolver/.test(byline), { dividerText, byline, turn: (await last(handed))?.turn, agent: (await last(handed))?.agentName });

      // 9 Stop: the model call is held, Stop is pressed twice, and the run is cancelled once with no tool step after it.
      const stoppable = await thread('ag_fraud');
      const sent = askIn(stoppable, 'Hold wire W-48213 please (hold 8 seconds)');
      // Pressed as soon as Stop shows, often before the first frame names the run: that press is kept and sent then.
      await anyStop.waitFor({ timeout: 60_000 });
      await anyStop.click();
      // The press shows at once: the stopped frame can take seconds, and a page still reading "Replying" gets pressed again.
      const pressShown = (await seen(stopping, 1_000)) && (await stopping.isDisabled().catch(() => false)) && /Stopping…/.test(await page.getByTestId('running-line').innerText().catch(() => ''));
      await anyStop.click({ timeout: 2_000 }).catch(() => undefined);
      await replyDone(await sent, 120_000);
      await seen(page.getByText(STOPPED), 30_000);
      const stored = await last(stoppable);
      const notice = await seen(page.getByText(stoppedLine(stored), { exact: true }), 5_000);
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
      await w.close();
    };

    // 11 Reload: the page says the reply is still working, then the same reply arrives without another load or send.
    const reloaded = async () => {
      const w = await open();
      const slow = await w.begin(20);
      // The reply as the conversation read names it right before the reload, kept beside the screenshots.
      writeFileSync(join(SHOTS, 'before-reload.json'), JSON.stringify((await last(slow.tid)) ?? null, null, 2));
      await w.reload();
      const saysWorking = await seen(w.working, 25_000);
      await w.mark();
      await shot(w.page, 'still-working');
      const after = await w.ended(slow.tid);
      await shot(w.page, 'finished-after-reload');
      await w.close();
      check('11 a page reloaded during a reply says it is still working, then shows the whole reply once, with one message sent', slow.running && saysWorking && whole(after) && w.sends.length === 1, { running: slow.running, saysWorking, ...after, sends: w.sends.length });
    };

    // 12 Stop after a reload: the page learnt the run from the conversation, so one press cancels it.
    const stopAfterReload = async () => {
      const w = await open();
      const halted = await w.begin(20, WIRE);
      await w.reload();
      const workingAgain = await seen(w.working, 45_000);
      await w.press(w.stop);
      // The reply ends stopped once the held call returns.
      await seen(w.page.getByText(STOPPED), 90_000);
      const reply = await last(halted.tid);
      const stoppedNotice = await seen(w.page.getByText(stoppedLine(reply), { exact: true }), 5_000);
      await w.close();
      check('12 Stop works on a reply the page rejoined after a reload: one cancel, and the reply ends stopped', halted.running && workingAgain && w.cancels.length === 1 && stoppedNotice && reply?.stopped === true && !reply.running, { running: halted.running, workingAgain, cancels: w.cancels.length, stoppedNotice, stopped: reply?.stopped });
    };

    // 13 Leaving chat closes the reply's stream; coming back inside the app rejoins it.
    const leftAndBack = async () => {
      const w = await open();
      const { page } = w;
      const left = await w.begin(20);
      const sinceLeft = { follows: 0, reads: 0 };
      let back = false;
      page.on('request', (r) => back && r.method() === 'GET' && (FOLLOW.test(r.url()) ? sinceLeft.follows++ : READ.test(r.url()) && sinceLeft.reads++));
      await w.mark();
      // She has left once the page has closed the stream of the reply she sent, which it does just after it leaves chat.
      const streamClosed = armed(page.waitForEvent('requestfailed', { predicate: (r) => r.method() === 'POST' && MESSAGES.test(r.url()), timeout: 30_000 }));
      await w.leaveChat();
      const leftChat = await Promise.race([streamClosed.then(() => true, () => false), new Promise((r) => setTimeout(() => r(false), 10_000))]);
      back = true;
      await page.goBack();
      await page.waitForURL((u) => u.pathname === `/chat/${left.tid}`, { timeout: 20_000 });
      // What the page and the service each say at the moment she is back, for a run where the line never shows.
      await shot(page, 'back-in-chat');
      const atReturn = await last(left.tid);
      const lineBack = await w.line.innerText({ timeout: 1_000 }).catch(() => '');
      const workingBack = await seen(w.working, 20_000);
      const requestsBack = { ...sinceLeft };
      const afterReturn = await w.ended(left.tid);
      await w.close();
      check('13 a person who leaves chat during a reply and comes back sees it still working, then the whole reply once', left.running && workingBack && whole(afterReturn) && w.sends.length === 1, {
        running: left.running,
        workingBack,
        ...afterReturn,
        sends: w.sends.length,
        atReturn: { running: atReturn?.running === true, runId: atReturn?.runId ?? null, content: atReturn?.content ?? null },
        leftChat,
        lineBack,
        followsWhileWaiting: requestsBack.follows,
        readsWhileWaiting: requestsBack.reads,
        followsInAll: sinceLeft.follows,
      });
    };

    // 14 A refused Stop: the first cancel is answered as the service answers when the run it names is no longer the
    // one writing the reply. The press is kept, and the run the conversation names as running is asked to stop.
    const refusedStop = async () => {
      const w = await open();
      const { page } = w;
      // The line beside Stop says the page is on the reply again.
      const refused = await w.reloadOnto(20, WIRE);
      let refusals = 0;
      let keptStopping = false;
      await page.route(CANCEL, async (route) => {
        if (!isPost(route)) return route.continue();
        if (refusals++ === 0) return refuseWith(route, 409, 'run_finished', 'The run has already ended.');
        // Read while the second cancel is held here, so the reply cannot have ended stopped yet.
        keptStopping = await w.stopping.isVisible().catch(() => false);
        await route.continue().catch(() => undefined);
      });
      await w.press(w.stop);
      if (!(await waitFor(() => w.cancels.length > 1, 15_000))) keptStopping = await w.stopping.isVisible().catch(() => false);
      await seen(page.getByText(STOPPED), 90_000);
      const reply = await last(refused.tid);
      const refusedNotice = await seen(page.getByText(stoppedLine(reply), { exact: true }), 5_000);
      // A run that had already ended is no failed stop: nothing is told to her.
      const toldRefusal = await page.getByText(NOT_STOPPED).count();
      await shot(page, 'stop-refused');
      await w.close();
      await endReply(refused.tid);
      check('14 a Stop refused with 409 on a rejoined reply is kept: the button still reads Stopping, nothing says the stop failed, a second cancel is sent, and the reply ends stopped', refused.running && refused.joined && w.cancels.length === 2 && keptStopping && toldRefusal === 0 && refusedNotice && reply?.stopped === true && !reply.running, {
        running: refused.running,
        rejoined: refused.joined,
        cancels: w.cancels.length,
        keptStopping,
        toldRefusal,
        refusedNotice,
        stopped: reply?.stopped,
        stillRunning: reply?.running === true,
      });
    };

    // 18 Two tabs. The first sent the message and streams its reply; the second opens the conversation meanwhile and
    // joins the same reply. Rating the earlier answer has the first tab read the conversation mid-reply, which tells
    // it the reply is running: it is streaming that reply already and opens no second connection to it.
    const twoTabs = async () => {
      const w = await open();
      const { page } = w;
      const shared = await thread('ag_fraud');
      await replyDone(await w.askIn(shared, HELP), 120_000);
      w.askIn(shared, `${HELP} (hold 30 seconds)`).catch(() => undefined);
      const sharedRunning = await running(shared, 30_000);
      const tab = await page.context().newPage();
      const tabFollows = [];
      const tabWrites = [];
      tab.on('request', (r) => {
        if (r.method() === 'GET' && FOLLOW.test(r.url())) tabFollows.push(Number(new URL(r.url()).searchParams.get('after')));
        if (r.method() === 'POST' && /\/runs\b/.test(r.url())) tabWrites.push(`${r.method()} ${new URL(r.url()).pathname}`);
      });
      await tab.goto(`${consoleUrl}/chat/${shared}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const tabWorking = await seen(tab.getByText('Still working'), 25_000);
      let rated = false;
      page.on('request', (r) => r.method() === 'PATCH' && (rated = true));
      const readAgain = armed(page.waitForResponse((r) => rated && r.request().method() === 'GET' && READ.test(r.url()), { timeout: 15_000 }));
      await w.press(page.getByRole('button', { name: 'Good answer' }).first());
      const readMidReply = (await readAgain.then(() => true, () => false)) && (await last(shared))?.running === true;
      const sharedDone = await over(shared, 120_000);
      const sharedText = (await last(shared))?.content ?? '';
      const answers = ((await call(`/v1/chat/threads/${shared}`)).body.data?.messages ?? []).filter((m) => m.role === 'assistant' && m.content === sharedText).length;
      const drawnOn = async (p) => {
        const text = p.getByRole('log').getByText(sharedText, { exact: true });
        const settledThere = await waitFor(async () => (await text.count()) === answers && (await p.getByTestId('running-line').count()) === 0, 30_000);
        return { settled: settledThere, times: await text.count(), failed: (await p.getByTestId('send-failed').count()) + (await p.getByTestId('reply-error').count()) };
      };
      const first = sharedText ? await drawnOn(page) : { settled: false };
      const second = sharedText ? await drawnOn(tab) : { settled: false };
      await shot(tab, 'second-tab');
      await w.close();
      check('18 a second tab opened on a running reply follows it once from its first frame and sends nothing, the tab that sent it opens no follow though it reads the conversation mid-reply, and both show the whole reply', sharedRunning && tabWorking && readMidReply && sharedDone && first.settled && first.failed === 0 && second.settled && second.failed === 0 && w.follows.length === 0 && tabFollows.length === 1 && tabFollows[0] === 0 && tabWrites.length === 0 && w.sends.length === 2, {
        running: sharedRunning,
        tabWorking,
        rated,
        readMidReply,
        done: sharedDone,
        answers,
        first,
        second,
        ownFollows: w.follows.length,
        tabFollows,
        tabWrites,
        sends: w.sends.length,
      });
    };

    // 20 Reloaded after Stop: the service has the stop and the run has not yet reached the call it ends at. The page
    // says so and asks for nothing more.
    const reloadedAfterStop = async () => {
      const w = await open();
      const { page } = w;
      const stopped = await w.reloadOnto(30, WIRE);
      const cancelled = armed(page.waitForResponse((r) => r.request().method() === 'POST' && CANCEL.test(r.url()), { timeout: 15_000 }));
      await w.press(w.stop);
      const accepted = await cancelled.then((r) => r.status(), () => 0);
      const stoppingStored = await waitFor(async () => { const m = await last(stopped.tid); return m?.running === true && m.stopping === true; }, 5_000);
      await w.reload();
      const saysStopping = await seen(w.line.filter({ hasText: 'Stopping…' }), 30_000);
      const pressable = await page.getByRole('button', { name: 'Stop' }).isEnabled().catch(() => null);
      const runningThen = (await last(stopped.tid))?.running === true;
      await shot(page, 'stopping-after-reload');
      const askedAgain = await waitFor(() => w.cancels.length > 1, 3_000);
      await seen(page.getByText(STOPPED), 105_000);
      const reply = await last(stopped.tid);
      const stoppedNow = await seen(page.getByText(stoppedLine(reply), { exact: true }), 5_000);
      await w.close();
      await endReply(stopped.tid);
      check('20 a page reloaded after Stop was pressed reads Stopping beside a disabled button while the reply still runs, sends no second cancel, and the reply ends stopped', stopped.running && stopped.joined && accepted === 200 && stoppingStored && saysStopping && pressable === false && runningThen && !askedAgain && w.cancels.length === 1 && stoppedNow && reply?.stopped === true, {
        running: stopped.running,
        joined: stopped.joined,
        accepted,
        stoppingStored,
        saysStopping,
        pressable,
        runningThen,
        cancels: w.cancels.length,
        stoppedNow,
        stopped: reply?.stopped,
      });
    };

    // 23 Offline during the reply: the page says so and offers nothing, then joins the reply it lost. The browser's own
    // switch refuses new requests but leaves an open stream alone, so the message goes through a relay that is cut with it.
    const offlineDuringReply = async () => {
      const w = await open();
      const { page } = w;
      const net = page.context();
      const relay = await startRelay();
      await page.route(MESSAGES, relay.route('POST'));
      await page.route(FOLLOW, relay.route('GET'));
      const cut = await w.begin(45);
      await w.mark();
      await net.setOffline(true);
      const sentStreams = relay.size();
      relay.cut();
      const saysLost = await seen(page.getByText(LOST), 5_000);
      await page.waitForTimeout(4_000);
      const offeredOffline = (await w.notSent.count()) + (await w.retry.count());
      await shot(page, 'offline');
      const stillOut = cut.running && (await last(cut.tid))?.running === true;
      const readsBefore = w.reads.length;
      await net.setOffline(false);
      const joinedBack = await seen(w.working, 15_000);
      const readsBack = w.reads.length - readsBefore;
      // The connection goes a second time, now under the joined reply and for longer than its three tries last.
      const followedAgain = await waitFor(() => relay.size() === 1, 5_000);
      await net.setOffline(true);
      relay.cut();
      const saysLostAgain = await seen(page.getByText('Connection lost', { exact: true }), 5_000);
      await page.waitForTimeout(9_000);
      const gaveUp = (await w.notSent.count()) + (await w.retry.count()) + (await page.getByTestId('reply-error').count());
      const stillOutAgain = (await last(cut.tid))?.running === true;
      await net.setOffline(false);
      const joinedAgain = await seen(w.working, 15_000);
      const afterCut = await w.ended(cut.tid);
      const questions = await w.times(`${HELP} (hold 45 seconds)`);
      const storedOnce = await questionsIn(cut.tid);
      await w.close();
      relay.close();
      check('23 a page that loses its connection during the reply it asked for says so and offers no Retry, and once back reads the conversation once, joins the reply, waits out a second and longer loss the same way, and shows the reply whole, the question once', stillOut && sentStreams === 1 && followedAgain && saysLostAgain && gaveUp === 0 && stillOutAgain && joinedAgain && saysLost && offeredOffline === 0 && joinedBack && readsBack === 1 && whole(afterCut) && questions === 1 && w.sends.length === 1 && storedOnce === 1, {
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
        questions,
        sent: w.sends.length,
        storedOnce,
      });
    };

    // 33 A message refused while the page still reads how the reply before it ended keeps its text and its Retry. The
    // browser holds that read back, and refuses the message itself, as the service refuses one sent too fast.
    const refusedTooSoon = async () => {
      const w = await open();
      const { page } = w;
      const tid = await thread('ag_fraud');
      await w.askIn(tid, `${HELP} (hold 5 seconds)`);
      let holdRead = true;
      let release;
      const released = new Promise((resolve) => (release = resolve));
      let readsHeld = 0;
      await page.route(READ, async (route) => {
        if (holdRead && isGet(route)) {
          readsHeld += 1;
          await released;
        }
        return route.continue().catch(() => undefined);
      });
      const endReadHeld = await waitFor(() => readsHeld > 0, 60_000);
      const sendDuringRead = await seen(w.send, 10_000);
      let refusedOnce = 0;
      await page.route(MESSAGES, (route) => (isPost(route) && refusedOnce++ === 0 ? refuseWith(route, 429, 'rate_limited', 'Too many messages. Wait a moment.') : route.continue()));
      const TYPED = 'And what do you know about me?';
      await w.say(TYPED);
      const toldRefused = await seen(page.getByText('Too many messages. Wait a moment.'), 10_000);
      holdRead = false;
      release();
      await page.waitForTimeout(4_000);
      const textKept = await w.times(TYPED);
      const retryKept = await w.retry.count();
      await w.press(w.retry);
      const retried = await waitFor(async () => (await questionsIn(tid)) === 2 && (await over(tid, 1)), 60_000);
      await w.close();
      check('33 a message refused while the page still reads the end of the reply before it keeps its text and Retry, and Retry sends it', endReadHeld && sendDuringRead && toldRefused && textKept === 1 && retryKept === 1 && retried, { endReadHeld, sendDuringRead, toldRefused, textKept, retryKept, retried });
    };

    // 27 The service dies mid-reply and is started again after the dead reply's lease has lapsed (15 seconds). Nothing
    // of the reply was written, so the page offers the question again instead of waiting for a reply nobody writes.
    const serviceKilled = async () => {
      const w = await open();
      const { page } = w;
      const anyStop = page.getByRole('button', { name: 'Stop' });
      const crashed = await w.begin(60);
      await w.mark();
      const crashedRun = (await last(crashed.tid))?.runId;
      await stack.crashAgents(20_000);
      const offeredAfter = await seen(w.notSent.getByText('The reply stopped before anything of it was written. Send it again.'), 40_000);
      const deadRunning = ((await call(`/v1/chat/threads/${crashed.tid}`)).body.data?.messages ?? []).some((m) => m.running);
      const deadStop = await call(`/v1/threads/${crashed.tid}/runs/${crashedRun}/cancel`, { method: 'POST' });
      const waitingOn = (await w.working.count()) + (await anyStop.count());
      const crashedOnce = await w.log.getByText(`${HELP} (hold 60 seconds)`, { exact: true }).count();
      await shot(page, 'service-restarted');
      await w.reload();
      const reloadedBox = await w.box.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      await w.log.getByText(`${HELP} (hold 60 seconds)`, { exact: true }).waitFor({ timeout: 60_000 });
      const waitingReloaded = (await w.working.count()) + (await anyStop.count());
      await w.mark();
      // While a reply reads as running there is no Send, only Stop.
      await w.box.fill(HELP);
      const sendable = await w.send.click({ timeout: 10_000 }).then(() => true, () => false);
      const nextAnswered = sendable ? await w.ended(crashed.tid) : { done: false };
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
      await w.close();
    };

    const waiting = () => waitingSteps({ call, thread, open, admin: A, shots: SHOTS });

    try {
      await warmUp();
      if (STEPS.given) return STEPS.runs('waiting') ? await sideBySide([[['40 to 44', waiting]]]) : undefined;
      await sideBySide([
        [['6 to 9', readAndStop]],
        [[11, reloaded], [12, stopAfterReload]],
        [[13, leftAndBack], [14, refusedStop]],
        [[18, twoTabs], [20, reloadedAfterStop]],
        [[23, offlineDuringReply], [33, refusedTooSoon]],
        [['40 to 44', waiting]],
      ]);
      await sideBySide([[[27, serviceKilled]]]);
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
