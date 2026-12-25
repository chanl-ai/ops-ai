// uc-959 a test chat streams typed events and a turn can be stopped, ui layer:
// docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 6 to 9 and 11 to 13. Headless Chromium against the console
// with platform sign-in, on the scripted model. Maya's chat draws the turn's plan with its steps' states, a helper the
// agent asked with a link to that helper's own steps, and a divider where the conversation was handed to another agent.
// Stop on a running turn calls the run's cancel route once, however often it is pressed, and the reply ends stopped
// with no tool step after it. A page reloaded during a slow reply, or left and opened again, says the reply is still
// working and finishes it in place, and Stop still works there.
import { approvePublishRequest, asRole, check, chromium, consoleSignIn, evidenceDir, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { MAYA, PASSWORD, PRIYA, agents, as } from '../../lib/workflow_ui.mjs';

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
        await page.waitForURL((u) => u.pathname === href, { timeout: 60_000 }).catch(() => undefined);
        traceOpens = !(await seen(page.getByText(/not found|could not load/i), 5_000)) && (await seen(page.getByText(/Card Dispute Resolver/), 30_000));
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
      const cancels = [];
      page.on('request', (r) => r.method() === 'POST' && CANCEL.test(r.url()) && cancels.push(r.url()));
      const stoppable = await thread('ag_fraud');
      const sent = say(stoppable, 'Hold wire W-48213 please (hold 8 seconds)');
      const stop = page.getByRole('button', { name: 'Stop' });
      // Pressed as soon as Stop shows, often before the first frame names the run: that press is kept and sent then.
      await stop.waitFor({ timeout: 60_000 });
      await stop.click();
      // The press shows at once: the stopped frame can take seconds, and a page still reading "Replying" gets pressed again.
      const stopping = page.getByRole('button', { name: 'Stopping…' });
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

      // 11 to 13: the model call is held long enough to load the page again while the reply runs.
      const sends = [];
      page.on('request', (r) => r.method() === 'POST' && MESSAGES.test(r.url()) && sends.push(r.url()));
      const talk = page.getByRole('log');
      const working = page.getByText('Still working');
      const begin = async (seconds) => {
        const tid = await thread('ag_fraud');
        say(tid, `What can you help me with? (hold ${seconds} seconds)`).catch(() => undefined);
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
      await page.reload({ waitUntil: 'domcontentloaded' });
      const saysWorking = await seen(working, 25_000);
      await mark();
      await page.screenshot({ path: join(SHOTS, 'still-working.png') });
      const afterReload = await ended(slow.tid);
      await page.screenshot({ path: join(SHOTS, 'finished-after-reload.png') });
      check('11 a page reloaded during a reply says it is still working, then shows the whole reply once, with one message sent', slow.running && saysWorking && whole(afterReload) && sends.length === 1, { running: slow.running, saysWorking, ...afterReload, sends: sends.length });

      // 12 Stop after a reload: the page learnt the run from the conversation, so one press cancels it.
      cancels.length = 0;
      const halted = await begin(60);
      await page.reload({ waitUntil: 'domcontentloaded' });
      const workingAgain = await seen(working, 45_000);
      await stop.click({ timeout: 10_000 }).catch(() => undefined);
      const stoppedNotice = await seen(page.getByText(/Stopped\. The answer above is what arrived before you stopped it\./), 30_000);
      const haltedReply = await last(halted.tid);
      check('12 Stop works on a reply the page rejoined after a reload: one cancel, and the reply ends stopped', halted.running && workingAgain && cancels.length === 1 && stoppedNotice && haltedReply?.stopped === true && !haltedReply.running, { running: halted.running, workingAgain, cancels: cancels.length, stoppedNotice, stopped: haltedReply?.stopped });

      // 13 Leaving chat closes the reply's stream; coming back inside the app rejoins it.
      sends.length = 0;
      const left = await begin(30);
      await mark();
      await page.locator('a[href="/work/connections"]').first().click();
      await page.waitForURL((u) => u.pathname === '/work/connections', { timeout: 20_000 });
      await page.goBack();
      await page.waitForURL((u) => u.pathname === `/chat/${left.tid}`, { timeout: 20_000 });
      const workingBack = await seen(working, 20_000);
      const afterReturn = await ended(left.tid);
      check('13 a person who leaves chat during a reply and comes back sees it still working, then the whole reply once', left.running && workingBack && whole(afterReturn) && sends.length === 1, { running: left.running, workingBack, ...afterReturn, sends: sends.length });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
