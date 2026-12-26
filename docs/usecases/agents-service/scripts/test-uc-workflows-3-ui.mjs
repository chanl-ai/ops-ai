// uc-workflows-3 a workflow started from chat outlasts the wait, ui layer:
// docs/usecases/agents-service/a-chat-shows-a-workflow-still-running.md. withUiStack's demo stack, signed in as James.
// No worker runs while the agent replies, so the run is still queued when the reply ends.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const AGENT = 'ag_advisor';
const CARD = 'Workflow customer summary';
const ASK = 'Run the customer summary workflow for Priya Natarajan.';

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
const armed = (p) => (p.catch(() => undefined), p);

/** The card of the workflow call, by the title a person reads. */
const cardOf = (page) => page.getByTestId('chat-tool-call').filter({ hasText: CARD }).first();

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

/**
 * What a person reads on the reply's two plan cards: the turn's plan (each step's status word and how many steps spin)
 * and the stored steps part ("N of M done" and how many steps spin). Each conversation here holds one reply.
 */
const plansOf = (page) =>
  page.evaluate(() => {
    const spinning = (card) => card.querySelectorAll('[aria-label="In progress"]').length;
    const turn = document.querySelector('[data-kind="plan"]');
    const stored = document.querySelector('[data-testid="widget"][data-shape="steps"]');
    const count = /(\d+) of (\d+) done/.exec(stored?.textContent ?? '');
    return {
      turn: turn && { words: [...turn.querySelectorAll('[data-testid="plan-step-status"]')].map((w) => w.textContent.trim()), spinning: spinning(turn) },
      stored: stored && count && { done: Number(count[1]), of: Number(count[2]), spinning: spinning(stored) },
    };
  });
const WORKED = 'In progress';
const DONE = 'Done';
/** Both cards are drawn with a step each, and neither shows a step as being worked. */
const atRest = (p) => !!p.turn && !!p.stored && p.turn.words.length > 0 && p.stored.of > 0 && p.turn.spinning === 0 && p.stored.spinning === 0 && !p.turn.words.includes(WORKED);
const allDone = (p) => atRest(p) && p.turn.words.every((w) => w === DONE) && p.stored.done === p.stored.of;
const noneDone = (p) => atRest(p) && !p.turn.words.includes(DONE) && p.stored.done === 0;
/** The plan cards once they are `wanted`, or what they still show after `ms`. */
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
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      const ask = async () => {
        const created = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: AGENT, kbIds: [] }) })).json();
        if (!created.data) throw new Error(`setup: ${JSON.stringify(created).slice(0, 300)}`);
        await page.goto(`${consoleUrl}/chat/${created.data.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const box = page.getByRole('textbox', { name: 'Message' });
        await box.waitFor({ timeout: 120_000 });
        await box.fill(ASK);
        const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 200_000 }));
        await page.getByRole('button', { name: 'Send', exact: true }).click();
        await replyDone(await sent, 200_000);
      };
      const runIdOnCard = async () => {
        const href = await cardOf(page).getByRole('link', { name: 'Open run' }).getAttribute('href', { timeout: 15_000 }).catch(() => null);
        return href?.split('/').pop() ?? '';
      };

      await ask();
      const first = await stateOf(page, 'running');
      const runId = await runIdOnCard();
      check('6 with no worker the card says running and links the run', first === 'running' && runId !== '', { state: first, runId });
      const working = await plansOf(page).catch(() => null);

      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const reloaded = await stateOf(page, 'running');
      check('7 after a reload the card still says running', reloaded === 'running', { state: reloaded });

      const worker = await stack.startWorker();
      const ended = await stateOf(page, 'success', 90_000);
      check('8 the card says success once the run ends, without a reload', ended === 'success', { state: ended });
      const live = await plansOnce(page, allDone);
      check('13 once the run ends no plan step of its reply is still being worked and each reads done, without a reload', allDone(live), { while_running: working, now: live });
      await worker.stop();

      // The summary is the run's own: the call recorded none, and its input does not hold it.
      const summary = (await (await fetch(`${agents}/v1/runs/${runId}`, { headers: J })).json()).data?.output?.summary;
      const header = cardOf(page).getByRole('button').first();
      if ((await header.getAttribute('aria-expanded', { timeout: 15_000 }).catch(() => null)) === 'false') await header.click();
      const drawn = summary ? await cardOf(page).filter({ hasText: JSON.stringify(summary).slice(1, -1) }).waitFor({ timeout: 15_000 }).then(() => true, () => false) : false;
      check('9 the opened card shows the result the run ended with', drawn, { summary, card: (await cardOf(page).innerText().catch(() => '')).slice(0, 400) });
      // On a phone the opened card holds its blocks: what a block draws ends where its nearest clipping box inside the
      // card ends, so a block that scrolls in place passes and one that pushes the card or the page wider does not.
      await page.setViewportSize({ width: 390, height: 844 });
      await cardOf(page).scrollIntoViewIfNeeded({ timeout: 15_000 }).catch(() => undefined);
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
      check('14 after a reload the plan steps of that reply still read done and none is being worked', allDone(kept), { state: again, now: kept });

      // TODO: the link from a run that waits for a person to its task, once a seeded workflow of ag_advisor holds a
      // review step (apps/console/src/lib/chat-run-card.test.ts proves the address until then).

      await ask();
      const second = await stateOf(page, 'running');
      const secondId = await runIdOnCard();
      check('11 a second conversation has its own run, shown as running', second === 'running' && secondId !== '' && secondId !== runId, { state: second, secondId, runId });

      const cancelled = await fetch(`${agents}/v1/runs/${secondId}/cancel`, { method: 'POST', headers: J });
      const failed = await stateOf(page, 'failed');
      check('12 the card of a cancelled run says failed, without a reload', cancelled.ok && failed === 'failed', { cancel: cancelled.status, state: failed });
      const stopped = await plansOnce(page, noneDone);
      check('15 the plan step of a cancelled run is not being worked and does not read done', noneDone(stopped), { state: failed, now: stopped });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
