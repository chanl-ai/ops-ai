// uc-121 a builder designs a workflow on a canvas that fills the page, ui layer: docs/usecases/console/workflow-canvas.md
//. withUiStack's demo stack, signed in through platform-service as James. A ten-step wire review is saved as a
// draft through the API, then opened in the editor at 1440px and 400px. Each step is checked on its own.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { saveAndPublish } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });

const node = (id, type, name, col, row, parameters) => ({ id, type, typeVersion: 1, name, parameters, position: { x: col * 290, y: row * 150 } });
const link = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
// Ten steps laid out left to right: wider than a 1440px canvas can show whole at a readable zoom.
const WORKFLOW = {
  schemaVersion: 2,
  id: 'uc121_wire_hold_review',
  name: 'Wire hold review',
  nodes: [
    node('start', 'ops.trigger.request', 'Wire flagged', 0, 1, { inputSchema: { type: 'object', properties: { wire_id: { type: 'string' }, customer_id: { type: 'string' } }, required: ['wire_id', 'customer_id'] } }),
    node('customer', 'ops.action.tool', 'Look up the customer', 1, 1, { operation: 'get_customer', input: { customer_id: '$.input.customer_id' } }),
    node('assess', 'ops.ai.agent', 'Assess the wire', 2, 1, { agent: 'ag_fraud', prompt: 'Assess this wire.', input: { wire_id: '$.input.wire_id' } }),
    node('risky', 'ops.flow.if', 'Risky?', 3, 1, { conditions: [{ left: '$.nodes.assess.out.text', op: 'contains', right: 'risky' }], combine: 'all' }),
    node('review', 'ops.flow.humanReview', 'Hold the wire?', 4, 0.4, { title: 'Hold this wire', approves: 'hold' }),
    node('hold', 'ops.action.tool', 'Place the hold', 5, 0.2, { operation: 'place_wire_hold', input: { wire_id: '$.input.wire_id' }, approvedBy: 'review' }),
    node('record', 'ops.data.set', 'Record the decision', 6, 0.2, { values: { wire_id: '$.input.wire_id', decision: 'held' } }),
    node('held', 'ops.flow.end', 'Held', 7, 0.2, { outcome: 'held' }),
    node('released', 'ops.flow.end', 'Released', 5, 1.6, { outcome: 'released' }),
    node('failed', 'ops.flow.end', 'Needs a person', 4, 2.4, { outcome: 'needs_a_person' }),
  ],
  connections: [
    link('start', 'payload', 'customer'), link('customer', 'ok', 'assess'), link('customer', 'refused', 'failed'), link('customer', 'error', 'failed'),
    link('assess', 'ok', 'risky'), link('assess', 'error', 'failed'), link('risky', 'true', 'review'), link('risky', 'false', 'released'),
    link('review', 'approve', 'hold'), link('review', 'reject', 'released'), link('hold', 'ok', 'record'), link('hold', 'refused', 'failed'),
    link('hold', 'error', 'failed'), link('record', 'out', 'held'),
  ],
};

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

await withUiStack(
  async (consoleUrl) => {
    const J = as(await tokenFor(JAMES));
    const saved = await (await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: WORKFLOW }) })).json();
    check('0 the ten-step workflow saves as a draft', !!saved.data?.version, saved);

    const browser = await chromium.launch();
    try {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      const sidebar = () => page.locator('[data-slot="sidebar"]').first().getAttribute('data-state');
      // The sidebar starts folded (Chat, where the console opens, wants the room); James opens it himself first, so the
      // editor's own fold, and putting it back on leaving, can be seen.
      if ((await sidebar()) === 'collapsed') {
        await page.locator('[data-sidebar="trigger"]').first().click();
        await page.waitForTimeout(300);
      }
      const sidebarBefore = await sidebar();
      const canvas = page.getByTestId('definition-canvas');
      const open = async () => {
        await page.goto(`${consoleUrl}/workflows/definitions/${WORKFLOW.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        await page.waitForTimeout(500);
      };
      await open();

      // 1. The canvas fills the page: sidebar collapsed, no side columns, actions in the header.
      await step('1 the sidebar collapses and the canvas takes the width, actions in the header', async () => {
        const box = await canvas.boundingBox();
        const header = await page.getByTestId('page-header').getByTestId('definition-problems').count();
        const inspector = await page.getByTestId('definition-inspector').count();
        check('1 the sidebar collapses and the canvas takes the width, actions in the header', sidebarBefore === 'expanded' && (await sidebar()) === 'collapsed' && box.width > 1200 && header === 1 && inspector === 0, { sidebarBefore, box, header, inspector });
      });

      // 2. A readable zoom: never below 0.65, and the trigger is in view.
      await step('2 the graph opens at a readable zoom with the trigger in view', async () => {
        const zoom = await canvas.locator('.react-flow__viewport').evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).a);
        const c = await canvas.boundingBox();
        const t = await canvas.locator('[data-node-id="start"]').boundingBox();
        const inView = t.x >= c.x && t.x + t.width <= c.x + c.width && t.y >= c.y && t.y + t.height <= c.y + c.height;
        check('2 the graph opens at a readable zoom with the trigger in view', zoom >= 0.649 && inView, { zoom, c, t });
      });

      // 3. Fullscreen takes the window and Escape gives it back; every canvas control is named.
      await step('3 fullscreen and back, every control named', async () => {
        await page.getByRole('button', { name: 'Fullscreen' }).click();
        const full = await canvas.boundingBox();
        await page.keyboard.press('Escape');
        const back = await canvas.getAttribute('data-fullscreen');
        const unnamed = await canvas.locator('button').evaluateAll((bs) => bs.filter((b) => !(b.getAttribute('aria-label') || b.innerText.trim())).length);
        check('3 fullscreen and back, every control named', full.width === 1440 && full.height === 900 && back === null && unnamed === 0, { full, back, unnamed });
      });

      // 3b. One click on a step opens its settings straight away: the sheet is in the page by the next frame.
      await step('3b one click on a step opens its settings at once', async () => {
        const node = canvas.locator('[data-node-id="hold"]');
        const box = await node.boundingBox();
        await page.mouse.click(box.x + 40, box.y + 20);
        const atOnce = await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => r(!!document.querySelector('[data-testid="step-sheet-body"]')))));
        const later = await page.getByTestId('step-sheet-body').waitFor({ timeout: 2_000 }).then(() => true, () => false);
        check('3b one click on a step opens its settings at once', atOnce && later, { atOnce, later });
        await page.keyboard.press('Escape');
        await page.getByTestId('step-sheet-body').waitFor({ state: 'detached', timeout: 10_000 }).catch(() => undefined);
      });

      // 4. A refused step: clear the hold step's operation; the step turns red and the count shows the error.
      await step('4 a refused step is marked and counted', async () => {
        await canvas.locator('[data-node-id="hold"]').dblclick();
        await page.getByTestId('definition-node-all-settings').click();
        await page.getByTestId('definition-node-parameters').fill(JSON.stringify({ input: { wire_id: '$.input.wire_id' }, approvedBy: 'review' }));
        await page.getByTestId('definition-problems').getByText('1 problem').waitFor({ timeout: 30_000 });
        const marked = await canvas.locator('[data-node-id="hold"]').getAttribute('data-error');
        await page.getByTestId('definition-problems').click();
        const listed = await page.getByTestId('definition-check').filter({ hasText: 'operation' }).count();
        check('4 a refused step is marked and counted', marked === 'true' && listed === 1, { marked, listed });
        await page.keyboard.press('Escape');
        await page.keyboard.press('Escape');
      });

      // 4b. A warning (two branches meeting with no Join) marks its step and is counted, and never stops the save.
      await step('4b a warning marks its step and is counted, and the workflow saves with it', async () => {
        const FORK = {
          schemaVersion: 2,
          id: 'uc121_fork_without_join',
          name: 'Fork without a join',
          nodes: [
            node('start', 'ops.trigger.request', 'Asked', 0, 1, { inputSchema: { type: 'object', properties: { id: { type: 'string' } } } }),
            node('left', 'ops.data.set', 'Note the left', 1, 0.4, { values: { side: 'left' } }),
            node('right', 'ops.data.set', 'Note the right', 1, 1.6, { values: { side: 'right' } }),
            node('done', 'ops.flow.end', 'Done', 2, 1, { outcome: 'done' }),
          ],
          connections: [link('start', 'payload', 'left'), link('start', 'payload', 'right'), link('left', 'out', 'done'), link('right', 'out', 'done')],
        };
        const savedFork = await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: FORK }) });
        const said = await savedFork.json().catch(() => ({}));
        await page.goto(`${consoleUrl}/workflows/${FORK.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('definition-problems').getByText(/\d+ warnings?/).waitFor({ timeout: 60_000 });
        const counter = (await page.getByTestId('definition-problems').innerText()).trim();
        const marked = await page.locator('[data-node-id="done"] [data-testid="node-warning"]').count();
        check(
          '4b a warning marks its step and is counted, and the workflow saves with it',
          savedFork.status === 201 && /warning/.test(counter) && marked === 1 && (said.data?.warnings ?? []).some((w) => w.node === 'done'),
          { status: savedFork.status, warnings: said.data?.warnings, counter, marked },
        );
      });

      // 5. At 400px the page does not scroll sideways.
      await step('5 no sideways scroll at 400px', async () => {
        await page.setViewportSize({ width: 400, height: 860 });
        await open();
        const width = await page.evaluate(() => document.documentElement.scrollWidth);
        check('5 no sideways scroll at 400px', width === 400, { width });
        await page.setViewportSize({ width: 1440, height: 900 });
      });

      // 6. Leaving the page puts the sidebar back as it was.
      await step('6 the sidebar comes back on leaving', async () => {
        await page.goto(`${consoleUrl}/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.waitForTimeout(500);
        check('6 the sidebar comes back on leaving', (await sidebar()) === 'expanded', await sidebar());
      });

      // 7-10. The compact header (H1a): the worst states keep the canvas under one row, a cut-off name can be read whole,
      // About shows the description, and a failed read of the checks never says "No problems".
      const LONG = 'Review every flagged outbound wire above the daily limit for sanctions exposure, hold the risky ones for a person, and release the rest to the customer';
      const ABOUT = 'Holds risky wires for a person to read.';
      const WORST = 'uc121_header_worst';
      const chain = (broken) => {
        const mid = broken ? Array.from({ length: 12 }, (_, i) => node(`s${i + 1}`, 'ops.data.set', `Step ${i + 1}`, i + 1, 1, { values: 5 })) : [node('s1', 'ops.data.set', 'Note it', 1, 1, { values: { note: 'x' } })];
        const nodes = [node('start', 'ops.trigger.request', 'Wire flagged', 0, 1, { inputSchema: { type: 'object', properties: { wire_id: { type: 'string' } } } }), ...mid, node('done', 'ops.flow.end', 'Done', mid.length + 1, 1, { outcome: 'done' })];
        const ids = nodes.map((n) => n.id);
        return { schemaVersion: 2, id: WORST, name: LONG, description: ABOUT, nodes, connections: ids.slice(0, -1).map((id, i) => link(id, i === 0 ? 'payload' : 'out', ids[i + 1])) };
      };
      const worstReady = await step('7 setup: a live, paused workflow with a long name and 12 problems in its working copy', async () => {
        const made = await saveAndPublish(J, chain(false));
        const paused = await fetch(`${agents}/v1/workflows/definitions/${WORST}/pause`, { method: 'POST', headers: J });
        const view = (await (await fetch(`${agents}/v1/workflows/definitions/${WORST}`, { headers: J })).json()).data;
        const base = view.saveBase ?? { version: view.version, digest: view.digest };
        const put = await fetch(`${agents}/v1/workflows/definitions/${WORST}/working-copy`, { method: 'PUT', headers: J, body: JSON.stringify({ definition: chain(true), baseVersion: base.version, baseDigest: base.digest }) });
        check('7 setup: a live, paused workflow with a long name and 12 problems in its working copy', made.live && paused.ok && put.ok, { live: made.live, paused: paused.status, put: put.status });
        return made.live && paused.ok && put.ok;
      });
      const heightOf = () =>
        page.evaluate(() => {
          const top = document.querySelector('header')?.getBoundingClientRect().bottom ?? 0;
          const c = document.querySelector('[data-testid="definition-canvas"]').getBoundingClientRect();
          const stage = document.querySelector('[data-testid="definition-stage"]');
          const s = stage?.getBoundingClientRect();
          return {
            gap: Math.round(c.top - top),
            stage: stage ? { stage: stage.getAttribute('data-stage'), shown: s.width > 0 && s.top < c.top } : null,
            notices: [...document.querySelectorAll('[role="alert"]')].filter((a) => a.getBoundingClientRect().top > top && a.getBoundingClientRect().top < c.top).length,
            sideways: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
          };
        });
      const openWorst = async () => {
        await page.goto(`${consoleUrl}/build/workflows/definitions/${WORST}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        await page.waitForFunction(() => Number(document.querySelector('[data-testid="definition-problems"]')?.getAttribute('data-errors') ?? 0) >= 12, null, { timeout: 60_000 });
        await page.waitForTimeout(600);
      };
      if (worstReady) {
        await step('8 top bar to canvas stays within 60 px from 1024 and 100 px below, in the worst states', async () => {
          const seen = [];
          for (const [w, h, max] of [[1440, 900, 60], [1280, 800, 60], [1024, 768, 60], [768, 1024, 100], [390, 844, 100]]) {
            await page.setViewportSize({ width: w, height: h });
            await openWorst();
            const worst = await heightOf();
            // A failed save with its Retry: the save is refused and the header says so.
            await page.route(/\/working-copy/, (route) => (route.request().method() === 'PUT' ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error', message: 'The save failed.' } }) }) : route.continue()));
            // Tidy up changes the steps, and its save is refused.
            await page.getByTestId('canvas-tidy').click({ timeout: 10_000 });
            const failed = await page.locator('[data-testid="save-state"][data-state="failed"]').waitFor({ timeout: 30_000 }).then(() => true, () => false);
            const withFailure = await heightOf();
            await page.unroute(/\/working-copy/);
            seen.push({ w, max, worst, failed, withFailure });
          }
          check('8 top bar to canvas stays within 60 px from 1024 and 100 px below, in the worst states', seen.every((s) => s.failed && s.worst.gap <= s.max && s.withFailure.gap <= s.max && !s.worst.sideways && !s.withFailure.sideways), seen);
          check('9 Paused still shows in the row at every width, with a failed save as well', seen.every((s) => s.worst.stage?.stage === 'paused' && s.worst.stage.shown && s.withFailure.stage?.stage === 'paused' && s.withFailure.stage.shown), seen.map((s) => ({ w: s.w, worst: s.worst.stage, withFailure: s.withFailure.stage })));
        });

        await step('9b About in the More actions menu shows the description, and Esc gives focus back to More actions, at 1440 and 390', async () => {
          const got = [];
          for (const [w, h] of [[1440, 900], [390, 844]]) {
            await page.setViewportSize({ width: w, height: h });
            await openWorst();
            const opened = await page.getByTestId('definition-more').click({ timeout: 8_000 }).then(() => true, () => false);
            const item = page.getByRole('menuitem', { name: 'About' });
            const there = opened && (await item.count()) === 1;
            if (there) await item.click();
            const shown = there && (await page.locator('[role="dialog"], [data-radix-popper-content-wrapper]').filter({ hasText: ABOUT }).first().waitFor({ timeout: 5_000 }).then(() => true, () => false));
            await page.keyboard.press('Escape');
            const focusEnd = Date.now() + 2_000;
            let focused = null;
            while (Date.now() < focusEnd && focused !== 'definition-more') {
              focused = await page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName ?? null);
              if (focused !== 'definition-more') await page.waitForTimeout(100);
            }
            // The Resume dialog opens from a menu item too: Esc must give focus back the same way.
            await page.getByTestId('definition-more').click({ timeout: 8_000 }).catch(() => undefined);
            const resume = page.getByTestId('definition-resume-menu');
            const resumeThere = (await resume.count()) === 1;
            if (resumeThere) await resume.click();
            await page.getByRole('dialog').waitFor({ timeout: 5_000 }).catch(() => undefined);
            await page.keyboard.press('Escape');
            const resumeEnd = Date.now() + 2_000;
            let resumeFocused = null;
            while (Date.now() < resumeEnd && resumeFocused !== 'definition-more') {
              resumeFocused = await page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName ?? null);
              if (resumeFocused !== 'definition-more') await page.waitForTimeout(100);
            }
            got.push({ w, there, shown, focused, resumeThere, resumeFocused });
          }
          check('9b About in the More actions menu shows the description, and Esc gives focus back to More actions, at 1440 and 390', got.every((g) => g.there && g.shown && g.focused === 'definition-more' && g.resumeThere && g.resumeFocused === 'definition-more'), got);
        });

        await step('10 a cut-off name can be read whole by keyboard and by touch', async () => {
          const full = (p) => p.locator('[role="dialog"], [role="tooltip"], [data-radix-popper-content-wrapper]').filter({ hasText: LONG }).first();
          const trigger = (p) => p.getByTestId('page-title').getByRole('button');
          await page.setViewportSize({ width: 390, height: 844 });
          await openWorst();
          const buttons = await trigger(page).count();
          let byKeyboard = false;
          if (buttons === 1) {
            await trigger(page).focus();
            await page.keyboard.press('Enter');
            byKeyboard = await full(page).waitFor({ timeout: 5_000 }).then(() => true, () => false);
            await page.keyboard.press('Escape');
          }
          const phone = await (await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })).newPage();
          let byTouch = false;
          try {
            await phone.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await phone.getByLabel('Email').fill(JAMES);
            await phone.getByLabel('Password').fill(PASSWORD);
            await phone.getByRole('button', { name: /^Sign in/ }).first().click();
            await phone.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
            await phone.goto(`${consoleUrl}/build/workflows/definitions/${WORST}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await phone.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
            if ((await trigger(phone).count()) === 1) {
              await trigger(phone).tap();
              byTouch = await full(phone).waitFor({ timeout: 5_000 }).then(() => true, () => false);
            }
          } finally {
            await phone.context().close();
          }
          check('10 a cut-off name can be read whole by keyboard and by touch', buttons === 1 && byKeyboard && byTouch, { buttons, byKeyboard, byTouch });
        });
      }

      await step('11 when the checks cannot be read, the page never says No problems', async () => {
        const UNREAD = { ...chain(false), id: 'uc121_checks_unread', name: 'Checks unread' };
        await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: UNREAD }) });
        const seen = [];
        for (const [w, h] of [[1440, 900], [390, 844]]) {
          await page.setViewportSize({ width: w, height: h });
          await page.route(/\/workflows\/definitions\/validate/, (route) => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error', message: 'Checks failed.' } }) }));
          await page.goto(`${consoleUrl}/build/workflows/definitions/${UNREAD.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
          const texts = new Set();
          const end = Date.now() + 25_000;
          while (Date.now() < end) {
            const chip = page.getByTestId('definition-problems');
            if (await chip.count()) texts.add((await chip.innerText()).trim());
            if ([...texts].some((t) => /not read/i.test(t))) break;
            await page.waitForTimeout(250);
          }
          await page.unroute(/\/workflows\/definitions\/validate/);
          seen.push({ w, texts: [...texts] });
        }
        check('11 when the checks cannot be read, the page never says No problems', seen.every((s) => s.texts.some((t) => /checks not read/i.test(t)) && !s.texts.some((t) => /no problems/i.test(t))), seen);
      });

      // 12-14. The canvas room (decided 2026-12-22): Save is in the menu at every width, the canvas and the Batches and
      // Versions pages run to the page's edges, and the overview map is 96 px tall.
      const base = `${consoleUrl}/build/workflows/definitions/${WORKFLOW.id}`;
      await step('12 Save is Save now in the More actions menu at every width, and the row has no Save button', async () => {
        const seen = [];
        for (const [w, h] of [[1440, 900], [1024, 768], [768, 1024], [390, 844]]) {
          await page.setViewportSize({ width: w, height: h });
          await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
          const inRow = await page.locator('[data-testid="definition-save"]:visible').count();
          const opened = await page.getByTestId('definition-more').click({ timeout: 8_000 }).then(() => true, () => false);
          const item = page.getByTestId('definition-save-menu');
          const label = opened && (await item.isVisible()) ? (await item.innerText()).trim() : null;
          await page.keyboard.press('Escape');
          seen.push({ w, inRow, label });
        }
        check('12 Save is Save now in the More actions menu at every width, and the row has no Save button', seen.every((s) => s.inRow === 0 && s.label === 'Save now'), seen);
      });

      // Batches and Versions have no canvas, so their content keeps the app's normal page inset and is not measured.
      await step('13 the editor canvas runs to the page edges at 1440 and 390', async () => {
        const seen = [];
        for (const [w, h] of [[1440, 900], [390, 844]]) {
          await page.setViewportSize({ width: w, height: h });
          for (const [name, path, target] of [['editor', '', 'definition-canvas']]) {
            await page.goto(`${base}${path}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await page.getByTestId(target).waitFor({ timeout: 120_000 });
            await page.waitForTimeout(800);
            const gaps = await page.evaluate((id) => {
              const inset = (document.querySelector('[data-slot="sidebar-inset"]') ?? document.querySelector('main')).getBoundingClientRect();
              const r = document.querySelector(`[data-testid="${id}"]`).getBoundingClientRect();
              return { left: Math.round(r.left - inset.left), right: Math.round(inset.right - r.right), bottom: Math.round(Math.min(inset.bottom, innerHeight) - r.bottom) };
            }, target);
            seen.push({ w, name, ...gaps });
          }
        }
        check('13 the editor canvas runs to the page edges at 1440 and 390', seen.every((s) => s.left <= 1 && s.right <= 1 && s.bottom <= 1), seen);
      });

      await step('14 the overview map is 96 px tall', async () => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        const box = await page.locator('.react-flow__minimap').boundingBox();
        check('14 the overview map is 96 px tall', !!box && Math.abs(box.height - 96) <= 2, box);
      });

      // 15. A refused save on a phone: the row says Not saved with a Retry whose name says so, Start run and Publish move
      // into More actions (Publish off, with its reason readable by a screen reader), and Cmd/Ctrl+S saves.
      await step('15 on a phone a refused save shows Not saved and Retry, moves Start run and Publish into More actions, and Cmd/Ctrl+S saves', async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        await page.waitForTimeout(800);
        const answers = [];
        const noted = (r) => r.request().method() === 'PUT' && /\/working-copy/.test(r.url()) && answers.push(r.status());
        page.on('response', noted);
        let refuse = true;
        await page.route(/\/working-copy/, (route) =>
          refuse && route.request().method() === 'PUT'
            ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error', message: 'The save failed.' } }) })
            : route.continue(),
        );
        try {
          const first = canvas.locator('[data-testid="definition-node"]').first();
          const box = await first.boundingBox();
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
          await page.mouse.down();
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 60, { steps: 8 });
          await page.mouse.up();
          const state = page.getByTestId('save-state');
          const end = Date.now() + 30_000;
          while (Date.now() < end && (await state.getAttribute('data-state')) !== 'failed') await page.waitForTimeout(100);
          const seen = { failed: (await state.getAttribute('data-state')) === 'failed' };
          const word = await state.getByText('Not saved', { exact: true }).boundingBox();
          seen.rowSays = !!word && word.width > 8;
          seen.retryName = await page.getByRole('button', { name: 'Not saved, retry', exact: true }).isVisible();
          seen.runInRow = await page.locator('[data-testid="definition-start-run"]:visible').count();
          seen.publishInRow = await page.locator('[data-testid="definition-publish"]:visible').count();
          await page.getByTestId('definition-more').click({ timeout: 8_000 });
          seen.runInMenu = await page.getByTestId('definition-start-run-menu').isVisible();
          const publish = page.getByTestId('definition-publish-menu');
          seen.publishInMenu = await publish.isVisible();
          seen.publishOff = (await publish.getAttribute('aria-disabled')) === 'true';
          // The reason is read by a screen reader when it is the item's description, or part of the item's name.
          seen.reason = await publish.evaluate((el) => {
            const described = (el.getAttribute('aria-describedby') ?? '').split(/\s+/).map((id) => document.getElementById(id)?.textContent ?? '').join(' ');
            return /not saved/i.test(described) || /not saved/i.test(el.getAttribute('aria-label') ?? '');
          });
          seen.reasonInName = (await page.getByRole('menuitem', { name: /publish.*not saved/i }).count()) > 0;
          seen.reachable = seen.reason || seen.reasonInName;
          // The arrow keys must land on the blocked Publish, or a keyboard user never hears its reason.
          const walk = [];
          for (let i = 0; i < 8 && walk[walk.length - 1] !== 'definition-publish-menu'; i += 1) {
            await page.keyboard.press('ArrowDown');
            await page.waitForTimeout(150);
            walk.push(await page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName ?? null));
          }
          seen.keyboardReachesPublish = walk.includes('definition-publish-menu');
          seen.walk = walk;
          await page.keyboard.press('Escape');
          // Retry sits outside the live region, so a change of state reads out the state alone.
          seen.retryInLiveRegion = await page.locator('[role="status"] [data-testid="save-state-retry"]').count();
          refuse = false;
          const before = answers.length;
          await page.keyboard.press('ControlOrMeta+s');
          const saveEnd = Date.now() + 30_000;
          while (Date.now() < saveEnd && (await state.getAttribute('data-state')) !== 'saved') await page.waitForTimeout(100);
          seen.keySaves = (await state.getAttribute('data-state')) === 'saved' && answers.slice(before).includes(200);
          check(
            '15 on a phone a refused save shows Not saved and Retry, moves Start run and Publish into More actions, and Cmd/Ctrl+S saves',
            seen.failed && seen.rowSays && seen.retryName && seen.runInRow === 0 && seen.publishInRow === 0 && seen.runInMenu && seen.publishInMenu && seen.publishOff && seen.reachable && seen.keyboardReachesPublish && seen.retryInLiveRegion === 0 && seen.keySaves,
            { ...seen, answers },
          );
        } finally {
          page.off('response', noted);
          await page.unroute(/\/working-copy/);
        }
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { demo: true },
);

finish();
