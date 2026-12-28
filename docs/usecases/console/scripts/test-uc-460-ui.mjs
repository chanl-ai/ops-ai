// uc-460 A reviewer decides a Human Task beside a fixed decision panel, ui layer: docs/usecases/console/human-tasks-queue.md
//. The demo stack with a worker. James starts three card disputes: Marcus Bell's and Jordan Whitfield's end up
// on one case (Jordan's run is added to Marcus's case), Priya Natarajan's on its own and offered as options. By deadline alone
// Priya's task would sit between the other two; grouped by case it comes last. Maya, an approver, decides in the queue.
// Screenshots go to evidenceDir('460', 'uc').
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, FILES_PORT, PLATFORM_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { publishReviewOn } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
const SHOTS = evidenceDir('460', 'uc');

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
const json = async (r) => (await r.json()).data;
const until = async (probe, ms = 180_000) => {
  for (const end = Date.now() + ms; Date.now() < end; await new Promise((r) => setTimeout(r, 1000))) {
    const got = await probe();
    if (got) return got;
  }
  return probe();
};
async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
  }
}

// After Decide, either Confirm it's you opens (filled in) or the queue moves past the task; under load either can take a
// while, so this waits for whichever comes first instead of guessing a short timeout.
async function confirmIfAsked(page, decided) {
  const reauth = page.getByRole('dialog').filter({ hasText: /Confirm it/i });
  const moved = page.waitForURL((u) => u.searchParams.get('review') !== decided, { timeout: 90_000 }).then(() => 'moved');
  const asked = reauth.waitFor({ timeout: 90_000 }).then(() => 'asked');
  if ((await Promise.race([moved, asked]).catch(() => 'neither')) === 'asked') {
    await reauth.getByLabel(/password/i).first().fill(PASSWORD);
    await reauth.getByRole('button', { name: /confirm|sign in|continue/i }).last().click();
  }
}

await withUiStack(
  async (consoleUrl, stack) => {
    await stack.startWorker({ OPS_FILES_URL: files });
    mkdirSync(SHOTS, { recursive: true });
    // A new workspace publishes at once; step 12 needs a workflow publish that waits for a reviewer, so review is on
    // for workflows before anyone signs in (a policy change refuses older tokens).
    await publishReviewOn({ workflows: 'always' });
    const james = as(await tokenFor(JAMES));
    const maya = as(await tokenFor(MAYA));
    const agentId = (await json(await fetch(`${agents}/v1/agents?pageSize=1`, { headers: james })))?.data?.[0]?.id;
    if (!agentId) throw new Error('setup: no agent in Operations');
    const base = JSON.parse(readFileSync(join(ROOT, 'scripts/sample-team/workflows/card_dispute_intake.json'), 'utf8').replaceAll('{agent:dispute}', agentId));
    // The same dispute with its review offering options; an option named after a port takes that port, so the edges hold.
    const withOptions = structuredClone(base);
    withOptions.nodes.find((n) => n.id === 'review').parameters.options = [
      { name: 'approve', label: 'Give the provisional credit' },
      { name: 'reject', label: 'Decline the credit' },
    ];
    for (const [id, name, def] of [['uc460_dispute', 'Card dispute intake (uc-460)', base], ['uc460_options', 'Card dispute with options (uc-460)', withOptions]]) {
      const saved = await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: james, body: JSON.stringify({ definition: { ...def, id, name } }) });
      if (saved.status >= 300) throw new Error(`setup: saving ${id} answered ${saved.status} ${(await saved.text()).slice(0, 300)}`);
    }
    const start = async (workflowId, cardholder, amount, ssnLast4) =>
      (await json(await fetch(`${agents}/v1/runs/start`, { method: 'POST', headers: james, body: JSON.stringify({ workflowId, mode: 'test', values: { cardholder, ssnLast4, merchant: 'Coastal Air', amount, postedOn: '2026-10-16', cardType: 'credit', reason: 'Charged more than quoted.' } }) })))?.runId;
    const waitingAt = async (runId) =>
      until(async () => {
        const r = await json(await fetch(`${agents}/v1/runs/${runId}`, { headers: james }));
        return r?.waiting?.node === 'review' ? r : null;
      });
    // Made one after another so Marcus's is due first, Priya's second and Tom's last.
    const marcus = await start('uc460_dispute', 'Marcus Bell', '1,240.00', '4471');
    const wm = await waitingAt(marcus);
    const priya = await start('uc460_options', 'Priya Natarajan', '300.00', '9032');
    const wp = await waitingAt(priya);
    const tom = await start('uc460_dispute', 'Jordan Whitfield', '5,000.00', '5555');
    const wt = await waitingAt(tom);
    const state = async (runId) => {
      const r = await json(await fetch(`${agents}/v1/runs/${runId}`, { headers: james }));
      return { runId, status: r?.status, waiting: r?.waiting?.node, outcome: r?.outcome };
    };
    if (!wm || !wp || !wt) console.log('setup runs', JSON.stringify([await state(marcus), await state(priya), await state(tom)]));
    const caseOf = async (runId) => (await json(await fetch(`${agents}/reviews/${encodeURIComponent(`${runId}:review:1`)}`, { headers: maya })))?.caseId;
    const caseA = await caseOf(marcus);
    const linked = await fetch(`${agents}/v1/cases/${caseA}/events`, { method: 'POST', headers: james, body: JSON.stringify({ kind: 'run', ref: tom }) });
    const ids = { marcus: `${marcus}:review:1`, priya: `${priya}:review:1`, tom: `${tom}:review:1` };
    const listed = (await json(await fetch(`${agents}/reviews?view=open&group=case&pageSize=200`, { headers: maya })))?.data ?? [];
    const order = listed.map((r) => r.id).filter((i) => Object.values(ids).includes(i));
    check('0 the route orders the three by case: Marcus and Tom together, then Priya, with case titles', linked.status < 300 && order.join() === [ids.marcus, ids.tom, ids.priya].join() && !!listed.find((r) => r.id === ids.marcus)?.caseTitle, { linked: linked.status, order, caseA });

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      await page.setViewportSize({ width: 1280, height: 800 });
      const sidebar = () => page.locator('[data-slot=sidebar]').first().getAttribute('data-state');
      const shot = async (name) => {
        for (const [w, h, scheme] of [[1440, 900, 'light'], [1280, 800, 'light'], [1024, 768, 'light'], [375, 800, 'light'], [1280, 800, 'dark']]) {
          await page.emulateMedia({ colorScheme: scheme });
          await page.setViewportSize({ width: w, height: h });
          await page.waitForTimeout(700);
          await page.screenshot({ path: join(SHOTS, `${name}-${w}-${scheme}.png`) });
          if (w === 375 && (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth))) errors.push(`${name}: scrolls sideways at 375 px`);
        }
        await page.emulateMedia({ colorScheme: 'light' });
        await page.setViewportSize({ width: 1280, height: 800 });
      };

      await step('1 the queue lists the tasks under their cases, Marcus before Tom before Priya, with the open task beside it', async () => {
        await page.goto(`${consoleUrl}/reviews`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('queue-list').waitFor({ timeout: 120_000 });
        await page.getByTestId('decision-panel').waitFor();
        const shown = await page.evaluate((want) => [...document.querySelectorAll('[data-testid^=queue-item-]')].map((e) => e.dataset.testid.replace('queue-item-', '')).filter((i) => want.includes(i)), Object.values(ids));
        const header = await page.getByTestId(`queue-case-${caseA}`).innerText();
        await shot('queue');
        check('1 the queue lists the tasks under their cases, Marcus before Tom before Priya, with the open task beside it', shown.join() === [ids.marcus, ids.tom, ids.priya].join() && header.trim().length > 4 && header.trim() !== 'Case', { shown, header });
        // A seeded publish request reads as asked by Setup, never by an internal "seed".
        const queueText = await page.getByTestId('queue-list').innerText();
        check('1b no task in the queue says it was requested by seed', !/Requested by (the tools-service )?seed/.test(queueText), queueText.match(/Requested by [^\n]*/g));
      });

      await step('2 Decide stays in view while the panel scrolls', async () => {
        await page.getByTestId(`queue-item-${ids.marcus}`).click();
        await page.waitForURL((u) => u.searchParams.get('review') === ids.marcus);
        const body = page.getByTestId('decision-body');
        await body.evaluate((e) => e.scrollTo(0, e.scrollHeight));
        const box = await page.getByTestId('decide').boundingBox();
        await body.evaluate((e) => e.scrollTo(0, 0));
        const box2 = await page.getByTestId('decide').boundingBox();
        const inView = (b) => !!b && b.y >= 0 && b.y + b.height <= 800;
        check('2 Decide stays in view while the panel scrolls', inView(box) && inView(box2) && box?.y === box2?.y, { box, box2 });
      });

      await step('3 approving Marcus asks to confirm it is you when the task says so, records it, and opens Tom (same case) next', async () => {
        await page.getByTestId('option-approve').click();
        await page.getByTestId('decide').click();
        await confirmIfAsked(page, ids.marcus);
        await page.waitForURL((u) => u.searchParams.get('review') === ids.tom, { timeout: 60_000 });
        const moved = await until(async () => {
          const r = await json(await fetch(`${agents}/v1/runs/${marcus}`, { headers: james }));
          return r && r.waiting?.node !== 'review' ? r : null;
        }, 120_000);
        check('3 approving Marcus asks to confirm it is you when the task says so, records it, and opens Tom (same case) next', !!moved, { status: moved?.status });
      });

      await step('4 Priya’s option step shows each option with Decide named after the choice, and decides', async () => {
        await page.getByTestId(`queue-item-${ids.priya}`).click();
        await page.waitForURL((u) => u.searchParams.get('review') === ids.priya);
        const form = page.locator('[data-testid=option-decision-form][data-layout=panel]');
        await form.waitFor();
        const firstLabel = (await page.getByTestId('decide').innerText()).trim();
        await page.getByTestId('option-reject').click();
        const label = (await page.getByTestId('decide').innerText()).trim();
        const optionName = (await page.getByTestId('option-reject').locator('span.font-medium').first().innerText()).trim();
        await page.getByTestId('option-reason').fill('Merchant refund already on the way');
        await shot('option-step');
        await page.getByTestId('decide').click();
        await confirmIfAsked(page, ids.priya);
        const ended = await until(async () => {
          const r = await json(await fetch(`${agents}/v1/runs/${priya}`, { headers: james }));
          return r && r.waiting?.node !== 'review' ? r : null;
        }, 120_000);
        check('4 Priya’s option step shows each option with Decide named after the choice, and decides', label === optionName && label !== firstLabel && !!ended, { firstLabel, label, optionName, status: ended?.status });
      });

      await step('5 no Reassign is offered', async () => {
        await page.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(ids.tom)}`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('task-more').click();
        await page.getByTestId('open-case').waitFor();
        const items = (await page.getByRole('menuitem').allInnerTexts()).map((t) => t.trim());
        await shot('more-menu');
        await page.keyboard.press('Escape');
        check('5 no Reassign is offered', items.includes('Assign to me') && !items.some((t) => /^(Assign to…|Reassign)/.test(t)), { items });
        // A write approval has no case and no Return, so once it is Maya's nothing is left for the menu to hold.
        const opened = await fetch(`${agents}/v1/tasks`, { method: 'POST', headers: james, body: JSON.stringify({ type: 'write_approval', params: { title: 'Hold CHQ-2219 for the levy notice', call: { tool: 'place_hold', input: { account_id: 'CHQ-2219', amount: 3250, currency: 'EUR', reason: 'NS-1' } } } }) });
        const held = await json(opened);
        if (opened.status !== 201) throw new Error(`setup: the write approval answered ${opened.status} ${JSON.stringify(held).slice(0, 300)}`);
        const mine = await until(async () => {
          const got = await json(await fetch(`${agents}/reviews/${encodeURIComponent(held.id)}`, { headers: maya }));
          return got?.status === 'pending' ? got : null;
        }, 60_000);
        const taken = await json(await fetch(`${agents}/reviews/assign`, { method: 'POST', headers: maya, body: JSON.stringify({ ids: [mine.id] }) }));
        await page.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(mine.id)}`, { waitUntil: 'domcontentloaded' });
        // The task's own decision is drawn before the menu is counted: it hands the menu its Return.
        const assigned = await page.getByTestId('decision-panel').getByText(/^Assigned to /).waitFor({ timeout: 60_000 }).then(() => 1, () => 0);
        await page.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => undefined);
        const decides = await page.getByTestId('decision-panel').getByTestId('decide').count();
        const menus = await page.getByTestId('task-more').count();
        await shot('no-more-menu');
        check('5 a task whose menu would be empty shows no menu', taken?.updated?.includes(mine.id) && assigned === 1 && decides === 1 && menus === 0, { updated: taken?.updated, assigned, decides, menus });
        // Declined, so the steps below find the queue as step 4 left it.
        const declined = await fetch(`${agents}/reviews/${encodeURIComponent(mine.id)}/decision`, { method: 'POST', headers: maya, body: JSON.stringify({ decision: 'rejected', reason: 'uc-460 is done with it' }) });
        if (declined.status !== 200) throw new Error(`setup: declining the write approval answered ${declined.status} ${(await declined.text()).slice(0, 300)}`);
      });

      await step('6 the old task address and a decided task open here', async () => {
        await page.goto(`${consoleUrl}/reviews/${encodeURIComponent(ids.tom)}`, { waitUntil: 'domcontentloaded' });
        await page.waitForURL((u) => u.pathname === '/work/tasks' && u.searchParams.get('review') === ids.tom, { timeout: 60_000 });
        await page.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(ids.marcus)}`, { waitUntil: 'domcontentloaded' });
        const decided = await page.getByTestId('task-decided').innerText({ timeout: 60_000 });
        check('6 the old task address and a decided task open here', /^Decided by /.test(decided.trim()), { decided });
      });

      await step('7 All tasks keeps the table with its views', async () => {
        await page.goto(`${consoleUrl}/reviews/all`, { waitUntil: 'domcontentloaded' });
        await page.locator('[data-testid^=review-row-]').first().waitFor({ timeout: 60_000 });
        check('7 All tasks keeps the table with its views', (await page.getByRole('tab', { name: /Resolved/ }).count()) > 0);
      });

      // The sidebar starts folded (the console opens on Chat) and keeps the person's own choice from page to page.
      await step('8 a sidebar opened on Human Tasks stays open on the next page', async () => {
        await page.goto(`${consoleUrl}/work/tasks`, { waitUntil: 'domcontentloaded' });
        await page.getByRole('button', { name: 'Toggle Sidebar' }).first().click({ timeout: 60_000 });
        await page.waitForTimeout(500);
        const opened = await sidebar();
        await page.goto(`${consoleUrl}/cases`, { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(1500);
        const state = await sidebar();
        check('8 a sidebar opened on Human Tasks stays open on the next page', opened === 'expanded' && state === 'expanded', { opened, state, url: page.url() });
      });
      await step('10 the search runs on the server: a customer’s name lists only that task', async () => {
        await page.goto(`${consoleUrl}/work/tasks?view=open`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('queue-list').waitFor({ timeout: 60_000 });
        const asked = page.waitForRequest((r) => r.url().includes('/reviews?') && r.url().includes('search=Jordan'), { timeout: 30_000 });
        await page.getByTestId('tasks-search').fill('Jordan');
        await asked;
        await page.waitForFunction((id) => { const items = [...document.querySelectorAll('[data-testid^=queue-item-]')]; return items.length > 0 && items.every((e) => e.dataset.testid === `queue-item-${id}`); }, ids.tom, { timeout: 30_000 });
        await page.getByTestId('tasks-search').fill('nobody by this name');
        await page.getByTestId('queue-no-match').waitFor({ timeout: 30_000 });
        await shot('search-none');
        check('10 the search runs on the server: a customer’s name lists only that task', true);
      });

      await step('11 a viewer sees the task with no actions', async () => {
        const viewerErrors = [];
        const viewer = await consoleSignIn(browser, consoleUrl, 'r.menon@harborpine.example', PASSWORD, viewerErrors);
        viewer.setDefaultTimeout(60_000);
        await viewer.setViewportSize({ width: 1440, height: 900 });
        await viewer.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(ids.tom)}`, { waitUntil: 'domcontentloaded' });
        await viewer.getByTestId('decision-panel').waitFor({ timeout: 120_000 });
        await viewer.screenshot({ path: join(SHOTS, 'member-1440-light.png') });
        await viewer.setViewportSize({ width: 390, height: 844 });
        await viewer.waitForTimeout(700);
        await viewer.screenshot({ path: join(SHOTS, 'member-390-light.png') });
        const offered = await viewer.getByTestId('task-more').count();
        check('11 a viewer sees the task with no actions', offered === 0 && viewerErrors.length === 0, { offered, viewerErrors: viewerErrors.slice(0, 3) });
      });
      await step('12 a publish request has Approve and Reject in the pinned bar and Return in More, in one step with a reason; a workflow task has no Return', async () => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(ids.tom)}`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('decision-panel').waitFor({ timeout: 60_000 });
        await page.getByTestId('task-more').click();
        const onWorkflow = await page.getByTestId('task-return').count();
        await page.keyboard.press('Escape');
        // A publish request is a task of the team that owns what it ships, and only that team's reviewers are shown it
        // (services/agents-service/src/ops_agents/api/publish_reviews.py, require_publish_reviewer). The demo's one
        // pending request is Security's tool module, so James asks to publish a workflow of Maya's own team.
        const asked = await fetch(`${agents}/v1/workflows/definitions/uc460_dispute/publish-requests`, { method: 'POST', headers: james, body: '{}' });
        const request = await json(asked);
        if (asked.status >= 300 || request?.status !== 'pending') throw new Error(`setup: the publish request answered ${asked.status} ${JSON.stringify(request).slice(0, 300)}`);
        await page.goto(`${consoleUrl}/work/tasks?view=open`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('queue-list').waitFor({ timeout: 60_000 });
        const publishRow = page.locator('[data-testid^=queue-item-]', { hasText: /^Publish Card dispute intake \(uc-460\)/ }).first();
        const publishId = (await publishRow.getAttribute('data-testid')).replace('queue-item-', '');
        await publishRow.click();
        const bar = page.getByTestId('task-bar');
        await bar.getByTestId('review-approve').waitFor({ timeout: 60_000 });
        const reject = await bar.getByTestId('review-reject').count();
        // Return opens the reason box with its own Return and Cancel; Cancel closes it without returning.
        await page.getByTestId('task-more').click();
        await page.getByTestId('task-return').click();
        await page.getByTestId('return-confirm').waitFor();
        await page.getByTestId('return-cancel').click();
        await page.getByTestId('return-confirm').waitFor({ state: 'detached' });
        const stillOpen = (await json(await fetch(`${agents}/reviews/${encodeURIComponent(publishId)}`, { headers: maya })))?.status;
        await page.getByTestId('task-more').click();
        await page.getByTestId('task-return').click();
        await page.locator('#decision-reason').fill('Add the missing eval first');
        await shot('publish-return');
        await page.getByTestId('return-submit').click();
        const returned = await until(async () => {
          const got = await json(await fetch(`${agents}/reviews/${encodeURIComponent(publishId)}`, { headers: maya }));
          return got?.status === 'returned' ? got : null;
        }, 60_000);
        check('12 a publish request has Approve and Reject in the pinned bar and Return in More, in one step with a reason; a workflow task has no Return', reject === 1 && onWorkflow === 0 && stillOpen === 'pending' && !!returned, { reject, onWorkflow, stillOpen, returned: returned?.status });
      });

      await step('13 on a phone the task holds the focus and closing it gives it back to its row', async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${consoleUrl}/work/tasks?view=open`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('queue-list').waitFor({ timeout: 60_000 });
        const row = page.getByTestId(`queue-item-${ids.tom}`);
        await row.focus();
        await page.keyboard.press('Enter');
        // The sheet is a visible modal dialog before any key is pressed, so the Tabs below run with the overlay open.
        await page.getByTestId('task-sheet').waitFor({ state: 'visible' });
        const modal = await page.getByTestId('task-sheet').getAttribute('aria-modal');
        for (let i = 0; i < 25; i += 1) await page.keyboard.press('Tab');
        const inside = await page.evaluate(() => !!document.activeElement?.closest('[data-testid=task-sheet]'));
        await page.keyboard.press('Escape');
        // The sheet stays mounted when closed (a half-made decision survives a resize), so closed is hidden; a timeout fails the step.
        await page.getByTestId('task-sheet').waitFor({ state: 'hidden', timeout: 10_000 });
        const back = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
        await page.setViewportSize({ width: 1280, height: 800 });
        check('13 on a phone the task holds the focus and closing it gives it back to its row', modal === 'true' && inside && back === `queue-item-${ids.tom}`, { modal, inside, back });
      });
      // WCAG 1.4.10: at 390 and 375 px every control of the pinned bar is inside the window, and More opens its menu there.
      await step('14 the pinned bar and its More menu are reachable at 390 and 375 px', async () => {
        const seen = [];
        for (const width of [390, 375]) {
          await page.setViewportSize({ width, height: 844 });
          await page.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(ids.tom)}`, { waitUntil: 'domcontentloaded' });
          await page.getByTestId('task-bar').waitFor({ state: 'visible', timeout: 60_000 });
          await page.getByTestId('task-more').waitFor({ state: 'visible' });
          const out = await page.evaluate(() => [...document.querySelectorAll('[data-testid=task-bar] button')].map((b) => { const r = b.getBoundingClientRect(); return { id: b.dataset.testid ?? b.getAttribute('aria-label'), left: Math.round(r.left), right: Math.round(r.right) }; }).filter((b) => b.left < 0 || b.right > window.innerWidth));
          await page.getByTestId('task-more').click();
          const first = page.getByRole('menuitem').first();
          await first.waitFor({ state: 'visible' });
          const box = await first.boundingBox();
          await page.keyboard.press('Escape');
          await page.getByRole('menu').waitFor({ state: 'hidden' });
          const sheetOpen = await page.getByTestId('task-sheet').isVisible();
          seen.push({ width, out, menuInside: !!box && box.x >= 0 && box.x + box.width <= width, sheetOpen });
        }
        check('14 the pinned bar and its More menu are reachable at 390 and 375 px', seen.every((w) => w.out.length === 0 && w.menuInside && w.sheetOpen), seen);
        await page.setViewportSize({ width: 1280, height: 800 });
      });
      check('9 no page errors and no sideways scroll at 375 px', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, agentsEnv: { OPS_FILES_URL: files } },
);
finish();
