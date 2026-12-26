// uc-workflows-3 a workflow started from chat outlasts the wait, ui layer:
// docs/usecases/agents-service/a-chat-shows-a-workflow-still-running.md. withUiStack's demo stack, signed in as James.
// No worker runs while the agent replies, so the run is still queued when the reply ends. The last story runs a worker
// and a second agent, made here with a workflow that stops at a review; its rules for the fake model answer from what
// the system prompt says of the run, so the reply shows what the model was told.
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { AGENTS_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';
import { PEOPLE, publishAgent, signInAs } from '@ops-ai/usecase-runner/steps';
import { as as headersOf, saveAndPublish, settled, start } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const AGENT = 'ag_advisor';
const CARD = 'Workflow customer summary';
const ASK = 'Run the customer summary workflow for Priya Natarajan.';

// A purchase request that a person approves: the run stops at the review until someone answers it.
const REVIEWED = 'purchase_request';
const REVIEWED_TOOL = `workflow__${REVIEWED}`;
const REVIEWED_CARD = 'Workflow purchase request';
const REVIEWED_ASK = 'Send the purchase request for a label printer.';
const DONE_ASK = 'Is it done?';
const step = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (node, port, to) => ({ from: { node, port }, to: { node: to, port: 'in' } });
const REVIEWED_WORKFLOW = {
  schemaVersion: 2,
  id: REVIEWED,
  name: 'Purchase request',
  description: 'Send a purchase request to a person who approves or rejects it.',
  nodes: [
    step('start', 'ops.trigger.request', 'Request', { inputSchema: { type: 'object', properties: { item: { type: 'string', description: 'What to buy' } }, required: ['item'] } }),
    step('review', 'ops.flow.humanReview', 'Approve the purchase', { title: 'Buy {$.input.item}' }),
    step('bought', 'ops.flow.end', 'Approved', { outcome: 'approved' }),
    step('declined', 'ops.flow.end', 'Declined', { outcome: 'declined' }),
  ],
  connections: [link('start', 'payload', 'review'), link('review', 'approve', 'bought'), link('review', 'reject', 'declined')],
};

// A workflow that ends with an email in its output, for the chat's masking and the team's.
const CONTACT = 'store_contact';
const CONTACT_TOOL = `workflow__${CONTACT}`;
const CONTACT_CARD = 'Workflow store contact';
const CONTACT_ASK = 'Look up the store contact.';
const EMAIL = 'mia.tan@example.com';
const CONTACT_WORKFLOW = {
  schemaVersion: 2,
  id: CONTACT,
  name: 'Store contact',
  description: 'Look up who to write to at the store.',
  nodes: [step('start', 'ops.trigger.request', 'Request'), step('found', 'ops.flow.end', 'Found', { outcome: 'found', output: { contact: EMAIL } })],
  connections: [link('start', 'payload', 'found')],
};

/**
 * The demo's fake-model rules with this story's ahead of them, in a folder of their own. Asked whether it is done, the
 * model answers as the line about the run in its system prompt says, and quotes the start of that line: its reply is
 * "Yes, it is done" exactly when it was told that the run finished.
 */
function rulesWithTheReview() {
  const rules = JSON.parse(readFileSync(join(ROOT, 'services/models-service/seed/demo-fake-openai/script.json'), 'utf8'));
  const when = 'Send the purchase request for a (?P<item>[a-z ]+)';
  const call = { tool: REVIEWED_TOOL, arguments: { item: '{item}' } };
  const line = `${REVIEWED_TOOL}: (?P<how>[^{(\\n]{1,90})`;
  const contact = { tool: CONTACT_TOOL, arguments: {} };
  rules.rules.unshift(
    { when: 'Look up the store contact', ...contact },
    { when: 'Look up the store contact', tool: 'search_tools', arguments: { query: 'store contact' } },
    { when: 'Look up the store contact', after: 'search_tools', result: CONTACT_TOOL, ...contact },
    { when: 'Look up the store contact', after: CONTACT_TOOL, text: 'I looked it up.' },
    { when, ...call },
    { when, tool: 'search_tools', arguments: { query: 'purchase request' } },
    { when, after: 'search_tools', result: REVIEWED_TOOL, ...call },
    { when, after: REVIEWED_TOOL, text: 'I sent the purchase request.' },
    { when: 'Is it done\\?', told: `${REVIEWED_TOOL}: (?P<how>its run finished)`, text: 'Yes, it is done. I was told: {how}' },
    { when: 'Is it done\\?', told: line, text: 'It is not done yet. I was told: {how}' },
    { when: 'Is it done\\?', text: 'I was told nothing about a run.' },
  );
  const into = mkdtempSync(join(tmpdir(), 'uc-workflows-3-rules-'));
  writeFileSync(join(into, 'script.json'), JSON.stringify(rules));
  return into;
}

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
const armed = (p) => (p.catch(() => undefined), p);

/** The card of the workflow call, by the title a person reads. */
const cardOf = (page, title = CARD) => page.getByTestId('chat-tool-call').filter({ hasText: title }).first();

/** The card's state once it is `wanted`, or what it still is after `ms`. */
const stateOf = async (page, wanted, ms = 30_000) => {
  let state = null;
  for (const until = Date.now() + ms; Date.now() < until; ) {
    state = await cardOf(page).getAttribute('data-state', { timeout: 1_000 }).catch(() => null);
    if (state === wanted) break;
    await new Promise((r) => setTimeout(r, 500));
  }
  return state;
};

/** The run's state in words, as the card's badge reads. */
const badgeOf = (page) => cardOf(page).getByTestId('chat-run-status').innerText({ timeout: 15_000 }).then((t) => t.trim(), () => null);

/** Opens the card, and answers the headings of the blocks it then shows. */
const openedCard = async (page) => {
  const header = cardOf(page).getByRole('button').first();
  if ((await header.getAttribute('aria-expanded', { timeout: 15_000 }).catch(() => null)) === 'false') await header.click();
  await cardOf(page).locator('h4', { hasText: 'Parameters' }).waitFor({ timeout: 15_000 }).catch(() => undefined);
  return cardOf(page).evaluate((card) => ({ headings: [...card.querySelectorAll('h4')].map((h) => h.textContent.trim()), results: card.querySelectorAll('[data-testid="chat-run-result"]').length }));
};

/**
 * What a person reads of the reply's plan. A reply that holds its plan part draws the plan once, as the stored steps
 * part ("N of M done", how many steps spin, how many read failed or unknown); `turnCards` counts the turn's plan cards drawn
 * beside it, which is a second drawing of the same plan. Each conversation here holds one reply.
 */
const plansOf = (page) =>
  page.evaluate(() => {
    const icons = (card, label) => card.querySelectorAll(`[aria-label="${label}"]`).length;
    const stored = document.querySelector('[data-testid="widget"][data-shape="steps"]');
    const count = /(\d+) of (\d+) done/.exec(stored?.textContent ?? '');
    return {
      turnCards: document.querySelectorAll('[data-kind="plan"]').length,
      stored: stored && count && { done: Number(count[1]), of: Number(count[2]), spinning: icons(stored, 'In progress'), failed: icons(stored, 'Failed'), unknown: icons(stored, 'State unknown') },
    };
  });
/** The plan is drawn once: the steps part with a step, and no plan card of the turn beside it. */
const drawnOnce = (p) => !!p && !!p.stored && p.stored.of > 0 && p.turnCards === 0;
/** The one plan card shows no step as being worked. */
const atRest = (p) => drawnOnce(p) && p.stored.spinning === 0;
const allDone = (p) => atRest(p) && p.stored.done === p.stored.of;
const noneDone = (p) => atRest(p) && p.stored.done === 0 && p.stored.failed >= 1;
/** The plan once it is `wanted`, or what it still shows after `ms`. */
const plansOnce = async (page, wanted, ms = 15_000) => {
  let plans = null;
  for (const until = Date.now() + ms; Date.now() < until; ) {
    plans = await plansOf(page).catch(() => null);
    if (plans && wanted(plans)) break;
    await new Promise((r) => setTimeout(r, 500));
  }
  return plans;
};

await withUiStack(
  async (consoleUrl, stack) => {
    const J = as(await tokenFor(JAMES));

    const browser = await chromium.launch();
    try {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      const signIn = async (on) => {
        await on.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await on.getByLabel('Email').fill(JAMES);
        await on.getByLabel('Password').fill(PASSWORD);
        await on.getByRole('button', { name: /^Sign in/ }).first().click();
        await on.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      };
      await signIn(page);

      const send = async (text) => {
        const box = page.getByRole('textbox', { name: 'Message' });
        await box.waitFor({ timeout: 120_000 });
        await box.fill(text);
        const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 200_000 }));
        await page.getByRole('button', { name: 'Send', exact: true }).click();
        await replyDone(await sent, 200_000);
      };
      const newChat = async (agentId) => {
        const created = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId, kbIds: [] }) })).json();
        if (!created.data) throw new Error(`setup: ${JSON.stringify(created).slice(0, 300)}`);
        await page.goto(`${consoleUrl}/chat/${created.data.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        return created.data.id;
      };
      const ask = async (agentId = AGENT, text = ASK) => {
        await newChat(agentId);
        await send(text);
      };
      const runIdOnCard = async (title = CARD) => {
        const href = await cardOf(page, title).getByRole('link', { name: 'Open run' }).getAttribute('href', { timeout: 15_000 }).catch(() => null);
        return href?.split('/').pop() ?? '';
      };

      await ask();
      const first = await stateOf(page, 'running');
      const runId = await runIdOnCard();
      check('6 with no worker the card says running and links the run', first === 'running' && runId !== '', { state: first, runId });
      const working = await plansOf(page).catch(() => null);
      const badges = { queued: await badgeOf(page) };
      // The call recorded only where the run was (its id and `queued`), which is not a result: the open card shows the
      // parameters and no Result block until the run ends with one (step 9).
      const early = await openedCard(page).catch(() => null);
      check('17 the opened card of a run still going shows its parameters and no result', !!early && early.headings.includes('Parameters') && !early.headings.includes('Result') && early.results === 0, early);

      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const reloaded = await stateOf(page, 'running');
      check('7 after a reload the card still says running', reloaded === 'running', { state: reloaded });

      const worker = await stack.startWorker();
      const ended = await stateOf(page, 'success', 90_000);
      check('8 the card says success once the run ends, without a reload', ended === 'success', { state: ended });
      badges.finished = await badgeOf(page);
      const live = await plansOnce(page, allDone);
      check('13 once the run ends the reply draws its plan once, with every step done and none being worked, without a reload', allDone(live), { while_running: working, now: live });
      await worker.stop();

      // The summary is the run's own: the call recorded none, and its input does not hold it.
      const summary = (await (await fetch(`${agents}/v1/runs/${runId}`, { headers: J })).json()).data?.output?.summary;
      await openedCard(page).catch(() => null);
      const drawn = summary ? await cardOf(page).filter({ hasText: JSON.stringify(summary).slice(1, -1) }).waitFor({ timeout: 15_000 }).then(() => true, () => false) : false;
      check('9 the opened card shows the result the run ended with', drawn, { summary, card: (await cardOf(page).innerText().catch(() => '')).slice(0, 400) });
      // On a phone the opened card holds its blocks: what a block draws ends where its nearest clipping box inside the
      // card ends, so a block that scrolls in place passes and one that pushes the card or the page wider does not.
      await page.setViewportSize({ width: 390, height: 844 });
      await cardOf(page).scrollIntoViewIfNeeded({ timeout: 15_000 }).catch(() => undefined);
      // The heading of a block is drawn before its value, so both values are on the page before they are measured.
      await cardOf(page).locator('pre').nth(1).waitFor({ timeout: 15_000 }).catch(() => undefined);
      const phone = await cardOf(page).evaluate((card) => {
        const edge = (el) => Math.round(el.getBoundingClientRect().right * 10) / 10;
        const drawnTo = (el) => {
          let right = edge(el);
          for (let box = el.parentElement; box && box !== card; box = box.parentElement) if (getComputedStyle(box).overflowX !== 'visible') right = Math.min(right, edge(box));
          return right;
        };
        const blocks = [...card.querySelectorAll('pre')].filter((pre) => pre.getBoundingClientRect().width > 0);
        return { card: edge(card), blocks: blocks.map(drawnTo), headings: [...card.querySelectorAll('h4')].map((h) => h.textContent.trim()), page: document.scrollingElement.scrollWidth, window: window.innerWidth };
      });
      const held = phone.blocks.length >= 2 && phone.blocks.every((right) => right <= phone.card + 1) && phone.card <= phone.window && phone.page <= phone.window;
      check('10 at 390 the opened card holds its parameters and result, and the page does not scroll sideways', held && phone.headings.includes('Parameters') && phone.headings.includes('Result'), phone);
      await page.setViewportSize({ width: 1440, height: 1000 });

      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const again = await stateOf(page, 'success');
      const kept = await plansOnce(page, allDone);
      check('14 after a reload the reply still draws its plan once, with every step done and none being worked', allDone(kept), { state: again, now: kept });

      await ask();
      const second = await stateOf(page, 'running');
      const secondId = await runIdOnCard();
      check('11 a second conversation has its own run, shown as running', second === 'running' && secondId !== '' && secondId !== runId, { state: second, secondId, runId });

      // The person's connection drops for the reads of this run only: the card keeps the last state it read, with its
      // link, and says that it could not check again. The reads go through again before the run is cancelled.
      const readOfRun = (url) => url.pathname.endsWith(`/runs/${secondId}`);
      const dropped = (route) => route.abort('internetdisconnected');
      await page.route(readOfRun, dropped);
      const said = await cardOf(page).getByTestId('chat-run-state').filter({ hasText: /could not check it again/i }).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const offline = { state: await cardOf(page).getAttribute('data-state', { timeout: 5_000 }).catch(() => null), badge: await badgeOf(page), runId: await runIdOnCard(), line: await cardOf(page).getByTestId('chat-run-state').innerText({ timeout: 5_000 }).catch(() => '') };
      await page.unroute(readOfRun, dropped);
      check('18 a card that cannot read its run again keeps the last state and its link, and says it could not check again', said && offline.state === 'running' && offline.badge === 'Queued' && offline.runId === secondId, offline);

      // The service refuses this person the run: the answer is a 403 in place of the run, and the page is loaded again.
      const refuse = async (route) => route.fulfill({ response: await route.fetch(), status: 403, json: { error: { code: 'forbidden', message: 'You may not read this run.' } } });
      await page.route(readOfRun, refuse);
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const closed = await cardOf(page).getByTestId('chat-run-state').filter({ hasText: 'You cannot open this run.' }).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const unknown = (p) => atRest(p) && p.stored.unknown === 1 && p.stored.done === 0 && p.stored.failed === 0;
      const unread = await plansOnce(page, unknown);
      const refusedLine = await cardOf(page).getByTestId('chat-run-state').innerText({ timeout: 5_000 }).catch(() => '');
      check('22 a plan step whose run the reader may not open is drawn at rest as State unknown, and the card says so', closed && unknown(unread), { line: refusedLine, plan: unread });
      // A refused read is not asked again, so the page is loaded once more before the run is cancelled.
      await page.unroute(readOfRun, refuse);
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      await stateOf(page, 'running');
      await cardOf(page).getByRole('link', { name: 'Open run' }).waitFor({ timeout: 30_000 }).catch(() => undefined);

      const cancelled = await fetch(`${agents}/v1/runs/${secondId}/cancel`, { method: 'POST', headers: J });
      const failed = await stateOf(page, 'failed');
      check('12 the card of a cancelled run says failed, without a reload', cancelled.ok && failed === 'failed', { cancel: cancelled.status, state: failed });
      badges.cancelled = await badgeOf(page);
      check('16 the badge names the state of the run in words: queued, then finished, and cancelled for the cancelled run', badges.queued === 'Queued' && badges.finished === 'Finished' && badges.cancelled === 'Cancelled', badges);
      const stopped = await plansOnce(page, noneDone);
      check('15 the one plan of a cancelled run shows its step as failed, not being worked and not done', noneDone(stopped), { state: failed, now: stopped });

      // The service is killed while the reply waits for its run, so the reply never writes how its call ended. Opened
      // again, the chat has the call as it stood; a worker then ends the run and takes up the reply the kill left.
      const runIds = async () => (await (await fetch(`${agents}/v1/runs?workflowId=customer_summary`, { headers: J })).json()).data.data.map((r) => r.id);
      const known = await runIds();
      const cutId = await newChat(AGENT);
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.waitFor({ timeout: 120_000 });
      await box.fill(ASK);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      let left;
      for (const until = Date.now() + 60_000; !left && Date.now() < until; await new Promise((r) => setTimeout(r, 250))) left = (await runIds()).find((id) => !known.includes(id));
      if (!left) throw new Error('setup: the reply started no run');
      const shownWhileWaiting = { state: await stateOf(page, 'running', 10_000), runId: await runIdOnCard() };
      await stack.restartAgents();
      const cutReply = (await (await fetch(`${agents}/chat/threads/${cutId}`, { headers: J })).json()).data.messages.at(-1);
      const cut = cutReply.toolCalls?.find((c) => c.name === 'workflow__customer_summary')?.status === 'running';
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const reopened = { state: await stateOf(page, 'running'), runId: await runIdOnCard() };
      const after = await stack.startWorker();
      const followed = await stateOf(page, 'success', 90_000);
      const cutPlan = await plansOnce(page, allDone);
      const onceEach = (await runIds()).filter((id) => !known.includes(id));
      await after.stop();
      check(
        '26 the card of a reply cut by a kill of the service links its run and says success once the run ends, without a reload',
        cut && shownWhileWaiting.runId === left && reopened.state === 'running' && reopened.runId === left && followed === 'success' && allDone(cutPlan) && onceEach.length === 1,
        { cut, left, shownWhileWaiting, reopened, followed, plan: cutPlan, runs: onceEach },
      );

      // An agent with a workflow that stops at a review, both made and published as a builder does. Another run of it
      // waits before the chat's and one after, so the chat's task is not the only one, nor both first and last.
      const ops = await signInAs(PEOPLE.james);
      const made = await saveAndPublish(J, REVIEWED_WORKFLOW);
      if (!made.live) throw new Error(`setup: the purchase request workflow did not go live: ${JSON.stringify([made.saved, made.asked]).slice(0, 900)}`);
      const contact = await saveAndPublish(J, CONTACT_WORKFLOW);
      if (!contact.live) throw new Error(`setup: the store contact workflow did not go live: ${JSON.stringify([contact.saved, contact.asked]).slice(0, 900)}`);
      const { model } = (await (await fetch(`${agents}/v1/agents/${AGENT}`, { headers: J })).json()).data;
      const { agentId } = await publishAgent(ops, { name: 'Purchasing desk', role: 'Sends purchase requests for approval', model, instructions: 'Send purchase requests with the workflow.', toolIds: [`workflow:${REVIEWED}`, `workflow:${CONTACT}`] });
      await stack.startWorker();
      const waits = async (runId) => {
        const run = await settled(J, runId, { orWaiting: true, seconds: 60 });
        if (run?.status !== 'waiting') throw new Error(`setup: run ${runId} of the purchase request does not wait: ${JSON.stringify(run ?? null).slice(0, 500)}`);
        return run;
      };
      await waits(await start(J, REVIEWED, { item: 'desk lamp' }));

      await ask(agentId, REVIEWED_ASK);
      const gated = await cardOf(page, REVIEWED_CARD).getByTestId('chat-run-review').waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const reviewedId = await runIdOnCard(REVIEWED_CARD);
      const toTask = cardOf(page, REVIEWED_CARD).getByTestId('chat-run-review');
      const waiting = {
        badge: await cardOf(page, REVIEWED_CARD).getByTestId('chat-run-status').innerText({ timeout: 5_000 }).then((t) => t.trim(), () => null),
        link: gated ? (await toTask.innerText()).trim() : null,
        href: gated ? await toTask.getAttribute('href') : null,
        runId: reviewedId,
      };
      check('19 the card of a run that stops at a review says Waiting for a person and links Human Tasks', waiting.badge === 'Waiting for a person' && waiting.link === 'Open in Human Tasks' && /^\/work\/tasks\?/.test(waiting.href ?? ''), { ...waiting, chat: gated ? undefined : (await page.locator('main').innerText().catch(() => '')).slice(-800) });

      if (gated) {
        const task = (await waits(reviewedId)).waiting?.payload?.step_id;
        await waits(await start(J, REVIEWED, { item: 'paper shredder' }));
        const chatUrl = page.url();
        await toTask.click();
        await page.waitForURL((u) => u.pathname === '/work/tasks', { timeout: 60_000 }).catch(() => undefined);
        const panel = page.getByTestId('decision-panel');
        await panel.getByTestId('review-run-link').waitFor({ timeout: 60_000 }).catch(() => undefined);
        const opened = {
          address: new URL(page.url()).searchParams.get('review'),
          question: await panel.getByTestId('decision-question').innerText({ timeout: 5_000 }).then((t) => t.trim(), () => null),
          run: await panel.getByTestId('review-run-link').getAttribute('href', { timeout: 5_000 }).then((h) => h?.split('/').pop(), () => null),
        };
        check("20 the link opens the run's own task, not only the list", !!task && opened.address === task && opened.run === reviewedId && /label printer/.test(opened.question ?? ''), { task, runId: reviewedId, ...opened });

        await page.goBack({ waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.waitForURL(chatUrl, { timeout: 60_000 });
        await send(DONE_ASK);
        // The model quotes the line it was given about the run after "I was told", so the reply holds both.
        const reply = await page.getByText(/I was told/).last().innerText({ timeout: 30_000 }).then((t) => t.trim(), () => '');
        const told = /I was told: (.+)$/s.exec(reply)?.[1]?.trim() ?? '';
        const still = (await waits(reviewedId)).status;
        check('21 asked whether it is done while the run waits for a person, the model is not told that the run finished and the reply does not say so', told !== '' && !/\brun (has )?finished\b/i.test(told) && /^It is not done yet\./.test(reply), { run: still, told, reply });
      }

      // The team shows personal data in full and the agent masks it in its chats, as every new agent does. A policy
      // change refuses every older token, so James signs in again, in a page that holds nothing from before.
      const set = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/aiStepsMaskPersonalData`, { method: 'PUT', headers: await headersOf(JAMES), body: JSON.stringify({ value: false }) });
      if (!set.ok) throw new Error(`setup: the team's masking stayed on: ${set.status}`);
      const K = await headersOf(JAMES);
      const later = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      later.on('pageerror', (e) => errors.push(e.message));
      await signIn(later);
      const maskedId = (await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: K, body: JSON.stringify({ agentId, kbIds: [] }) })).json()).data.id;
      await later.goto(`${consoleUrl}/chat/${maskedId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await later.getByRole('textbox', { name: 'Message' }).fill(CONTACT_ASK, { timeout: 120_000 });
      await later.getByRole('button', { name: 'Send', exact: true }).click();
      const contactCard = cardOf(later, CONTACT_CARD);
      const toRun = contactCard.getByRole('link', { name: 'Open run' });
      await toRun.waitFor({ timeout: 90_000 }).catch(() => undefined);
      await contactCard.getByTestId('chat-run-status').filter({ hasText: 'Finished' }).waitFor({ timeout: 60_000 }).catch(() => undefined);
      if ((await contactCard.getByRole('button').first().getAttribute('aria-expanded', { timeout: 15_000 }).catch(() => null)) === 'false') await contactCard.getByRole('button').first().click();
      const inCard = await contactCard.getByTestId('chat-run-result').locator('pre').innerText({ timeout: 15_000 }).catch(() => '');
      await later.goto(new URL((await toRun.getAttribute('href', { timeout: 5_000 }).catch(() => null)) ?? '/', consoleUrl).href, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const onPage = await later.getByText(EMAIL).first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check("27 the card keeps to the agent's masking where the team shows real values, and the run's own page shows the value", /"contact": "Hidden"/.test(inCard) && !inCard.includes(EMAIL) && onPage, { inCard, onPage });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: rulesWithTheReview() },
);

finish();
