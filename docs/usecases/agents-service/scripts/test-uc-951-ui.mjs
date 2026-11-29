// uc-951 a builder adds steps that join the selected one, ui layer: docs/usecases/agents-service/a-builder-adds-steps-that-join.md.
// withUiStack's demo stack, signed in as James. An invoice check whose If has its true way wired is saved through the
// API; on the canvas James selects the If and adds a Human review, which arrives wired from the If's free false way.
// With focus on a button outside the canvas, N does nothing. No model is called.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
const node = (id, type, name, col, row, parameters) => ({ id, type, typeVersion: 1, name, parameters, position: { x: col * 290, y: row * 150 } });
const link = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const WORKFLOW = {
  schemaVersion: 2,
  id: `uc951_invoice_${Date.now().toString(36)}`,
  name: 'Invoice check',
  nodes: [
    node('start', 'ops.trigger.request', 'Invoice in', 0, 1, { inputSchema: { type: 'object', properties: { amount: { type: 'number' } } } }),
    node('check', 'ops.flow.if', 'Over the limit?', 1, 1, { conditions: [{ left: '$.input.amount', op: 'gt', right: 5000 }], combine: 'all' }),
    node('paid', 'ops.flow.end', 'Paid', 2, 0.4, { outcome: 'paid' }),
  ],
  connections: [link('start', 'payload', 'check'), link('check', 'true', 'paid')],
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
    // A version is saved only whole, so the If's free false way lives in the editor's working copy on top of it.
    const whole = { ...WORKFLOW, nodes: [...WORKFLOW.nodes, node('held', 'ops.flow.end', 'Held', 2, 1.6, { outcome: 'held' })], connections: [...WORKFLOW.connections, link('check', 'false', 'held')] };
    const made = await (await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: whole }) })).json();
    const base = (await (await fetch(`${agents}/v1/workflows/definitions/${WORKFLOW.id}`, { headers: J })).json()).data?.saveBase ?? {};
    const copy = { definition: WORKFLOW, baseVersion: base.version, baseDigest: base.digest };
    const saved = await fetch(`${agents}/v1/workflows/definitions/${WORKFLOW.id}/working-copy`, { method: 'PUT', headers: J, body: JSON.stringify(copy) });
    check('0 the invoice check saves as a draft with its false way free', !!made.data?.version && saved.status === 200, { made, copy: saved.status });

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
      await page.goto(`${consoleUrl}/workflows/definitions/${WORKFLOW.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const canvas = page.getByTestId('definition-canvas');
      await canvas.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
      await page.waitForTimeout(500);

      await step('1 a step added with the If selected arrives wired from its free false way', async () => {
        await page.locator('[data-testid="definition-node"][data-node-id="check"]').dblclick();
        await page.getByTestId('step-sheet').waitFor({ timeout: 10_000 });
        await page.keyboard.press('Escape');
        await page.getByTestId('step-sheet').waitFor({ state: 'hidden', timeout: 10_000 });
        await page.keyboard.press('n');
        const panel = page.getByTestId('step-list');
        await panel.waitFor({ timeout: 10_000 });
        await panel.getByPlaceholder('Search every step').fill('review');
        await panel.locator('[data-type="ops.flow.humanReview"]').click();
        await page.locator('.react-flow__node').nth(3).waitFor({ timeout: 10_000 });
        await page.waitForTimeout(500);
        const ids = await page.locator('.react-flow__edge').evaluateAll((es) => es.map((e) => e.getAttribute('data-testid')));
        const wired = ids.some((id) => /^rf__edge-check:false->[^:]+:in$/.test(id ?? ''));
        check('1 a step added with the If selected arrives wired from its free false way', wired && ids.length === 3, { ids });
      });

      await step('2 with focus on a button outside the canvas, N opens nothing', async () => {
        await page.keyboard.press('Escape');
        await page.getByTestId('definition-start-run').focus();
        await page.keyboard.press('n');
        await page.waitForTimeout(400);
        const opened = await page.getByTestId('step-list').isVisible();
        check('2 with focus on a button outside the canvas, N opens nothing', !opened, { opened });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { demo: true },
);

finish();
