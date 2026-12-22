// uc-761 a builder edits a workflow that saves itself, publishes it past its problems and compares its versions, ui
// layer: docs/usecases/console/workflow-drafts-and-versions.md. Signed in through platform-service: James (builder)
// edits, Priya (admin) saves on an old copy through the API, Maya approves reviews, Ravi (viewer) only looks.
import { approvePublishRequest, check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, PRIYA, agents, as, publishReviewOn } from '../../lib/workflow_ui.mjs';

const RAVI = 'r.menon@harborpine.example';
const ID = `uc761_${Math.random().toString(36).slice(2, 6)}`;
const node = (id, type, name, x, parameters) => ({ id, type, typeVersion: 1, name, ...(parameters ? { parameters } : {}), position: { x, y: 0 } });
const WORKFLOW = {
  schemaVersion: 2,
  id: ID,
  name: 'Card limit change (uc-761)',
  nodes: [node('start', 'ops.trigger.request', 'Limit asked', 0), node('note', 'ops.data.set', 'Note the new limit', 300, { values: { limit: '$.input.limit' } }), node('done', 'ops.flow.end', 'Done', 600, { outcome: 'done' })],
  connections: [
    { from: { node: 'start', port: 'payload' }, to: { node: 'note', port: 'in' } },
    { from: { node: 'note', port: 'out' }, to: { node: 'done', port: 'in' } },
  ],
};
const path = `/v1/workflows/definitions/${ID}`;
const view = async (h) => (await (await fetch(`${agents}${path}`, { headers: h })).json()).data;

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
    await publishReviewOn({ workflows: 'major' });
    const J = await as(JAMES);
    const M = await as(MAYA);
    const made = await (await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: WORKFLOW }) })).json();
    const asked = await (await fetch(`${agents}${path}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify({ note: 'first' }) })).json();
    await approvePublishRequest(asked.data, M);
    check('0 the workflow is live at version 1', made.data?.version === 1 && (await view(J)).liveVersion === 1, { made, asked });

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const saves = [];
      page.on('request', (r) => r.url().includes('/working-copy') && r.method() === 'PUT' && saves.push(r.url()));
      const state = () => page.getByTestId('save-state');
      const open = async () => {
        await page.goto(`${consoleUrl}/build/workflows/definitions/${ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
      };
      const settings = async (parameters) => {
        await page.locator('[data-testid="definition-node"]', { hasText: 'Note the new limit' }).click();
        await page.getByTestId('step-sheet').waitFor();
        if (!(await page.getByTestId('definition-node-parameters').isVisible())) await page.getByTestId('definition-node-all-settings').click();
        await page.getByTestId('definition-node-parameters').fill(JSON.stringify(parameters));
      };
      const saved = () => state().getByText(/Saved/).waitFor({ timeout: 30_000 });
      await open();

      await step('1 Save is disabled; nothing saved yet; no problems', async () => {
        const text = (await state().innerText()).trim();
        const chip = (await page.getByTestId('definition-problems').innerText()).trim();
        const saveButton = page.getByTestId('definition-save');
        check('1 Save is disabled; nothing saved yet; no problems', (await saveButton.isDisabled()) && saves.length === 0 && text === 'Saved' && chip === 'No problems', { text, chip, saves: saves.length });
      });

      await step('2 a change saves itself and makes no version', async () => {
        await settings({ values: { limit: '$.input.limit', reason: '$.input.reason' } });
        await state().getByText('Saving').waitFor({ timeout: 10_000 }).catch(() => undefined);
        await saved();
        const v = await view(J);
        check('2 a change saves itself and makes no version', saves.length >= 1 && v.versions.length === 1 && !!v.workingCopy && (await state().getAttribute('data-state')) === 'saved', { saves: saves.length, versions: v.versions.length });
      });

      await step('3 a broken step shows in the problems chip and still saves', async () => {
        await settings({ values: 5 });
        await page.locator('[data-testid="definition-problems"]:not([data-errors="0"])').waitFor({ timeout: 30_000 });
        const chip = (await page.getByTestId('definition-problems').innerText()).trim();
        await saved();
        const v = await view(J);
        check('3 a broken step shows in the problems chip and still saves', /^\d+ problems?$/.test(chip) && v.workingCopy.checks.some((c) => c.level === 'error') && v.versions.length === 1, { chip, checks: v.workingCopy.checks });
      });

      await step('4 leaving before the save lands asks first', async () => {
        await settings({ values: 6 });
        await page.locator('a[href="/build/workflows"]').first().click();
        await page.getByTestId('leave-guard').waitFor({ timeout: 5_000 });
        await page.getByTestId('leave-guard-keep').click();
        await saved();
        check('4 leaving before the save lands asks first', page.url().includes(ID));
      });

      await step('5 publish lists the problem and sends nothing', async () => {
        await page.keyboard.press('Escape');
        await page.getByTestId('definition-publish').click();
        await page.getByTestId('definition-publish-blockers').waitFor({ timeout: 30_000 });
        const submitDisabled = await page.getByTestId('definition-publish-submit').isDisabled();
        const v = await view(J);
        const fixes = await page.getByTestId('definition-publish-fix').count();
        await shootBothWidths(page, 'console', 'uc-761-publish-blocked', async () => page.waitForTimeout(300));
        await page.setViewportSize({ width: 1440, height: 1000 });
        check('5 publish lists the problem and sends nothing', submitDisabled && fixes >= 1 && v.versions.length === 1 && (await page.getByRole('dialog').count()) === 1, { fixes, versions: v.versions.length });
        await page.getByTestId('definition-publish-fix').first().click();
      });

      await step('6 a save made on an older copy is refused, naming who saved first', async () => {
        const P = await as(PRIYA);
        const r = await fetch(`${agents}${path}/working-copy`, { method: 'PUT', headers: P, body: JSON.stringify({ definition: WORKFLOW, baseVersion: 1, baseDigest: made.data.digest }) });
        const body = await r.json();
        check('6 a save made on an older copy is refused, naming who saved first', r.status === 409 && body.error?.code === 'stale_base' && body.error?.details?.savedBy === JAMES, body.error);
      });

      await step('7 a fixed step publishes for review with its change listed', async () => {
        await settings({ values: { limit: '$.input.limit', reason: '$.input.reason' } });
        await page.getByTestId('definition-problems').getByText('No problems').waitFor({ timeout: 30_000 });
        await saved();
        await page.keyboard.press('Escape');
        await page.getByTestId('definition-publish').click();
        await page.getByTestId('definition-changes').waitFor({ timeout: 30_000 });
        const listed = await page.getByTestId('definition-changes').innerText();
        const next = await page.getByTestId('definition-publish-next').innerText();
        await page.locator('#definition-publish-note').fill('Notes the reason with the new limit');
        await page.getByTestId('definition-publish-submit').click();
        await page.getByTestId('definition-review-link').waitFor({ timeout: 30_000 });
        const v = await view(J);
        check('7 a fixed step publishes for review with its change listed', listed.includes('Note the new limit') && /another person/.test(next) && v.versions.length === 2 && v.review?.version === 2 && !v.workingCopy, { listed, next, versions: v.versions.length });
        await approvePublishRequest({ id: v.review.id, status: 'pending' }, M);
      });

      await step('8 moving a step alone goes live with no review', async () => {
        await open();
        const box = await page.locator('[data-testid="definition-node"]', { hasText: 'Done' }).boundingBox();
        await page.mouse.move(box.x + 40, box.y + 12);
        await page.mouse.down();
        await page.mouse.move(box.x + 40, box.y + 160, { steps: 8 });
        await page.mouse.up();
        await saved();
        await page.getByTestId('definition-publish').click();
        await page.getByTestId('definition-publish-next').getByText(/goes live at once/).waitFor({ timeout: 30_000 });
        const blockers = await page.getByTestId('definition-publish-blockers').count();
        await page.getByTestId('definition-publish-submit').click();
        await page.waitForTimeout(1500);
        const v = await view(J);
        check('8 moving a step alone goes live with no review', blockers === 0 && v.liveVersion === 3 && !v.review, { blockers, live: v.liveVersion, review: v.review });
      });

      await step('9 Versions compares a setting old and new', async () => {
        await page.getByTestId('workflow-tab-versions').click();
        await page.getByTestId('definition-version-1').waitFor({ timeout: 30_000 });
        const listed = await page.locator('[data-testid^="definition-version-"]').count();
        await page.getByTestId('definition-compare-1').click();
        await page.getByTestId('definition-field-change').first().waitFor({ timeout: 30_000 });
        const fields = await page.getByTestId('definition-field-change').evaluateAll((els) => els.map((e) => e.getAttribute('data-field')));
        await shootBothWidths(page, 'console', 'uc-761-versions-compare', async () => page.waitForTimeout(300));
        await page.setViewportSize({ width: 1440, height: 1000 });
        check('9 Versions compares a setting old and new', listed >= 3 && fields.includes('parameters.values'), { listed, fields });
        await page.keyboard.press('Escape');
      });

      await step('10 restoring version 1 fills the working copy and adds no version', async () => {
        await page.getByTestId('definition-restore-1').click();
        await page.getByRole('dialog').getByRole('button', { name: 'Restore' }).click();
        await page.getByTestId('definition-version-working-copy').waitFor({ timeout: 30_000 });
        const v = await view(J);
        check('10 restoring version 1 fills the working copy and adds no version', v.versions.length === 3 && JSON.stringify(v.workingCopy?.definition.nodes[1].parameters) === JSON.stringify(WORKFLOW.nodes[1].parameters), { versions: v.versions.length });
        await open();
        await shootBothWidths(page, 'console', 'uc-761-canvas-saved', async () => page.waitForTimeout(300));
      });

      await step('11 a viewer sees the canvas with no save state and no Publish', async () => {
        const ravi = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
        await ravi.goto(`${consoleUrl}/build/workflows/definitions/${ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await ravi.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        const seen = { save: await ravi.getByTestId('save-state').count(), publish: await ravi.getByTestId('definition-publish').count(), viewOnly: await ravi.getByTestId('definition-view-only').count() };
        await shootBothWidths(ravi, 'console', 'uc-761-viewer', async () => ravi.waitForTimeout(300));
        check('11 a viewer sees the canvas with no save state and no Publish', seen.save === 0 && seen.publish === 0 && seen.viewOnly === 1, seen);
      });

      // The race: Reload refetches the workflow, and the canvas must open on that copy, not on the one read before it.
      // Five times in a row, each with the second person's page opened before the first person's save.
      await step('12 Reload shows the newest saved copy every time, five times in a row', async () => {
        const P = await as(PRIYA);
        const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
        // A busy main thread: the cache tells its readers a moment after the read lands, which is when a Reload that
        // takes the page's props at once would still hold the copy read before.
        await priya.addInitScript(() => {
          const real = window.setTimeout.bind(window);
          window.setTimeout = ((fn, ms, ...rest) => real(fn, ms === undefined || ms === 0 ? 60 : ms, ...rest));
        });
        const shown = [];
        for (let n = 1; n <= 5; n += 1) {
          await priya.goto(`${consoleUrl}/build/workflows/definitions/${ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await priya.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
          const read = await view(J);
          const mine = JSON.parse(JSON.stringify(read.workingCopy?.definition ?? read.definition));
          mine.nodes.find((x) => x.id === 'note').parameters = { values: { limit: '$.input.limit', from: `james${n}` } };
          const put = await fetch(`${agents}${path}/working-copy`, { method: 'PUT', headers: J, body: JSON.stringify({ definition: mine, baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest }) });
          const theirs = JSON.stringify({ values: { limit: '$.input.limit', from: `priya${n}` } });
          await priya.locator('[data-testid="definition-node"]', { hasText: 'Note the new limit' }).click();
          await priya.getByTestId('step-sheet').waitFor();
          if (!(await priya.getByTestId('definition-node-parameters').isVisible())) await priya.getByTestId('definition-node-all-settings').click();
          await priya.getByTestId('definition-node-parameters').fill(theirs);
          await priya.getByTestId('definition-stale').waitFor({ timeout: 30_000 });
          await priya.getByTestId('definition-stale-reload').click();
          await priya.getByTestId('definition-stale').waitFor({ state: 'detached', timeout: 30_000 });
          await priya.locator('[data-testid="definition-node"]', { hasText: 'Note the new limit' }).click();
          await priya.getByTestId('step-sheet').waitFor();
          if (!(await priya.getByTestId('definition-node-parameters').isVisible())) await priya.getByTestId('definition-node-all-settings').click();
          const val = await priya.getByTestId('definition-node-parameters').inputValue();
          // Long enough for an autosave to land, were one going to.
          await priya.waitForTimeout(3600);
          const after = JSON.stringify((await view(P)).workingCopy?.definition.nodes.find((x) => x.id === 'note').parameters);
          shown.push({ n, put: put.status, val: val.includes(`james${n}`), kept: after.includes(`james${n}`) && !after.includes(`priya${n}`) });
        }
        check('12 Reload shows the newest saved copy every time, five times in a row', shown.every((r) => r.put === 200 && r.val && r.kept), shown);
        await priya.close();
      });
      // A calm autosave: a save follows a person leaving a field, or 3 seconds with no change, and never a draft equal to
      // the stored copy. Each step restores the stored copy through the API, opens the page afresh and counts only the
      // saves the page sent. These checks carry no step number: the doc's table has no row for them.
      await page.setViewportSize({ width: 1440, height: 1000 });
      const IDLE_MS = 3600;
      const stored = async () => {
        const v = await view(J);
        return JSON.parse(JSON.stringify(v.workingCopy?.definition ?? v.definition));
      };
      const baseline = await stored();
      const restore = async (definition) => {
        const read = await view(J);
        const r = await fetch(`${agents}${path}/working-copy`, { method: 'PUT', headers: J, body: JSON.stringify({ definition, baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest }) });
        if (!r.ok) throw new Error(`the stored copy could not be put back: ${r.status} ${await r.text()}`);
      };
      const settle = async () => {
        await page.waitForTimeout(IDLE_MS);
        await saved();
      };
      const nameField = () => page.locator('#definition-node-name');
      const stepCard = (text) => page.locator('[data-testid="definition-node"]', { hasText: text });
      const openNameOf = async (text) => {
        await restore(baseline);
        await open();
        await stepCard(text).click();
        await page.getByTestId('step-sheet').waitFor();
        await nameField().click();
      };

      await step('calm 1 a change put back to what is stored saves nothing', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('Note the new limit, changed');
        await nameField().fill('Note the new limit');
        await nameField().blur();
        await page.waitForTimeout(IDLE_MS);
        check('calm 1 a change put back to what is stored saves nothing', saves.length === before, { sent: saves.length - before });
        await settle();
      });

      await step('calm 2 leaving a field saves it at once', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('Note the new limit, edited');
        await nameField().blur();
        await page.waitForTimeout(700);
        check('calm 2 leaving a field saves it at once', saves.length - before === 1, { sentWithin700ms: saves.length - before });
        await settle();
      });

      await step('calm 3 typing with short pauses saves nothing until the field is left', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('');
        for (const ch of 'abcdef') {
          await page.keyboard.type(ch);
          await page.waitForTimeout(1300);
        }
        const during = saves.length - before;
        await nameField().blur();
        check('calm 3 typing with short pauses saves nothing until the field is left', during === 0, { savesWhileTyping: during });
        await settle();
      });

      await step('calm 4 a slip of 2 px opens the step and saves nothing', async () => {
        await restore(baseline);
        await open();
        const box = await stepCard('Done').boundingBox();
        const press = async (dx, dy) => {
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          if (dx || dy) await page.mouse.move(box.x + 40 + dx, box.y + 12 + dy, { steps: 2 });
          await page.mouse.up();
        };
        // A press that does not move opens the step: the control the slip is judged against.
        await press(0, 0);
        await page.getByTestId('step-sheet').waitFor({ timeout: 10_000 });
        await page.keyboard.press('Escape');
        await page.getByTestId('step-sheet').waitFor({ state: 'hidden' });
        const before = saves.length;
        await press(2, 1);
        const opened = await page.getByTestId('step-sheet').waitFor({ timeout: 3_000 }).then(() => true, () => false);
        await page.waitForTimeout(IDLE_MS);
        check('calm 4 a slip of 2 px opens the step and saves nothing', opened && saves.length === before, { opened, saved: saves.length - before });
        await page.keyboard.press('Escape');
        await settle();
      });

      await step('calm 5 undoing Tidy up leaves the layout on screen stored', async () => {
        const scattered = JSON.parse(JSON.stringify(baseline));
        const spots = { start: { x: 0, y: 0 }, note: { x: 640, y: 380 }, done: { x: 60, y: -320 } };
        for (const n of scattered.nodes) if (spots[n.id]) n.position = spots[n.id];
        await restore(scattered);
        const at = (d) => JSON.stringify(d.nodes.map((n) => [n.id, n.position.x, n.position.y]));
        if (at(await stored()) !== at(scattered)) throw new Error(`the scattered layout was not stored: ${at(await stored())}`);
        await open();
        const before = saves.length;
        await page.getByTestId('canvas-tidy').click();
        await page.getByRole('button', { name: 'Undo', exact: true }).click();
        await page.waitForTimeout(IDLE_MS);
        check('calm 5 undoing Tidy up leaves the layout on screen stored', at(await stored()) === at(scattered), { stored: at(await stored()), onScreen: at(scattered), saved: saves.length - before, header: await state().getAttribute('data-state') });
        await settle();
      });

      await step('calm 6 one undo takes back a deleted step', async () => {
        await restore(baseline);
        await open();
        await stepCard('Done').click();
        await page.getByTestId('step-sheet').waitFor();
        await page.getByTestId('definition-node-delete').click();
        await page.getByTestId('step-sheet').waitFor({ state: 'hidden' });
        if ((await stepCard('Done').count()) !== 0) throw new Error('the step was not deleted');
        await page.getByTestId('definition-canvas').focus();
        await page.keyboard.press('Control+z');
        await page.waitForTimeout(700);
        check('calm 6 one undo takes back a deleted step', (await stepCard('Done').count()) === 1, { stepsNamedDone: await stepCard('Done').count() });
        await settle();
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, agentsEnv: { OPS_REGISTRY_AUTO_APPROVE: 'false' } },
);

finish();
