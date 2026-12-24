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
          await priya.waitForTimeout(1500);
          const after = JSON.stringify((await view(P)).workingCopy?.definition.nodes.find((x) => x.id === 'note').parameters);
          shown.push({ n, put: put.status, val: val.includes(`james${n}`), kept: after.includes(`james${n}`) && !after.includes(`priya${n}`) });
        }
        check('12 Reload shows the newest saved copy every time, five times in a row', shown.every((r) => r.put === 200 && r.val && r.kept), shown);
        await priya.close();
      });

      // Decided 2026-12-24: a paused agent blocks the publish. The row sends the builder to the agent, since the fix is
      // a resume there and not a change to the workflow.
      // Step 19's agent and workflow, which step 20 reviews.
      let payeeCase;
      await step('19 a paused agent blocks Publish with Open agent and no Fix, and clears once the agent is resumed', async () => {
        const P = await as(PRIYA);
        const payee = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: 'Payee checker (uc-761)', role: 'Checks new payees' }) })).json()).data;
        const sent = await (await fetch(`${agents}/v1/agents/${payee.id}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify({ version: payee.version, note: 'first' }) })).json();
        await approvePublishRequest(sent.data, M);
        const PAYEE_FLOW = `uc761_payee_${Math.random().toString(36).slice(2, 6)}`;
        const flow = {
          schemaVersion: 2,
          id: PAYEE_FLOW,
          name: 'New payee check (uc-761)',
          nodes: [
            node('start', 'ops.trigger.request', 'Payee added', 0),
            node('payee', 'ops.ai.agent', 'Check payee', 300, { agent: payee.id, prompt: 'Check the new payee.' }),
            node('note', 'ops.data.set', 'Note the new limit', 600, { values: { limit: '$.input.limit' } }),
            node('done', 'ops.flow.end', 'Done', 900, { outcome: 'done' }),
            node('failed', 'ops.flow.end', 'Failed', 900, { outcome: 'error' }),
          ],
          connections: [
            { from: { node: 'start', port: 'payload' }, to: { node: 'payee', port: 'in' } },
            { from: { node: 'payee', port: 'ok' }, to: { node: 'note', port: 'in' } },
            { from: { node: 'payee', port: 'error' }, to: { node: 'failed', port: 'in' } },
            { from: { node: 'note', port: 'out' }, to: { node: 'done', port: 'in' } },
          ],
        };
        const flowPath = `/v1/workflows/definitions/${PAYEE_FLOW}`;
        await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: flow }) });
        const first = await (await fetch(`${agents}${flowPath}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify({ note: 'first' }) })).json();
        await approvePublishRequest(first.data, M);
        const paused = await fetch(`${agents}/v1/agents/${payee.id}/paused`, { method: 'POST', headers: P, body: JSON.stringify({ paused: true }) });

        // A second problem on another step, so the dialog shows a Fix row beside the agent's row. Saved through the API:
        // this step is about the dialog, not the editor.
        const saveCopy = async (values) => {
          const read = (await (await fetch(`${agents}${flowPath}`, { headers: J })).json()).data;
          const d = JSON.parse(JSON.stringify(read.workingCopy?.definition ?? flow));
          d.nodes.find((x) => x.id === 'note').parameters = { values };
          return (await fetch(`${agents}${flowPath}/working-copy`, { method: 'PUT', headers: J, body: JSON.stringify({ definition: d, baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest }) })).status;
        };
        const brokePut = await saveCopy(5);
        await page.goto(`${consoleUrl}/build/workflows/definitions/${PAYEE_FLOW}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        await page.getByTestId('definition-publish').click();
        await page.getByTestId('definition-publish-blockers').waitFor({ timeout: 30_000 });
        const said = 'Payee checker (uc-761) is paused. Resume it to publish.';
        const listed = await page.getByTestId('definition-publish-blockers').innerText();
        const openAgent = page.getByTestId('definition-publish-open-agent');
        const opens = await openAgent.count();
        const href = opens === 1 ? await openAgent.getAttribute('href') : null;
        // The agent's row: the one problem row holding the paused message, with Open agent in it and no Fix.
        const pausedRow = page.getByTestId('definition-publish-problem-row').filter({ hasText: said });
        const rowHasNoFix = (await pausedRow.count()) === 1
          && (await pausedRow.getByTestId('definition-publish-open-agent').count()) === 1
          && (await pausedRow.getByTestId('definition-publish-fix').count()) === 0;
        const fixes = await page.getByTestId('definition-publish-fix').count();
        const submitOff = await page.getByTestId('definition-publish-submit').isDisabled();
        await shootBothWidths(page, 'console', 'uc-761-publish-paused-agent', async () => page.waitForTimeout(300));
        await page.setViewportSize({ width: 1440, height: 1000 });
        await page.keyboard.press('Escape');

        // The other problem fixed, Priya resumes the agent on its page, and Publish lists nothing.
        await page.goto('about:blank');
        const fixPut = { status: await saveCopy({ limit: '$.input.limit', reason: '$.input.reason' }) };
        const admin = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
        await admin.goto(`${consoleUrl}/build/agents/${payee.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByRole('button', { name: 'More actions' }).click();
        await admin.getByRole('menuitem', { name: /Resume agent/ }).click();
        // Resume asks no confirmation; its toast says the agent runs again.
        await admin.getByText('Resumed Payee checker (uc-761)').waitFor({ state: 'visible', timeout: 30_000 });
        let resumed = false;
        for (let tries = 0; tries < 30 && !resumed; tries += 1) {
          resumed = (await (await fetch(`${agents}/v1/agents/${payee.id}`, { headers: P })).json()).data?.paused === false;
          if (!resumed) await admin.waitForTimeout(1000);
        }
        await admin.close();
        await page.goto(`${consoleUrl}/build/workflows/definitions/${PAYEE_FLOW}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        await page.getByTestId('definition-publish').click();
        await page.getByTestId('definition-publish-next').waitFor({ timeout: 30_000 });
        const left = await page.getByTestId('definition-publish-blockers').count();
        const leftText = left ? await page.getByTestId('definition-publish-blockers').innerText() : '';
        payeeCase = { payee, flowPath };
        check(
          '19 a paused agent blocks Publish with Open agent and no Fix, and clears once the agent is resumed',
          paused.status === 200 && listed.includes(said) && listed.includes('Used by step Check payee') && opens === 1 && href === `/build/agents/${payee.id}` && rowHasNoFix && fixes >= 1 && submitOff && resumed && fixPut.status === 200 && left === 0,
          { paused: paused.status, brokePut, fixPut: fixPut.status, listed, opens, href, rowHasNoFix, fixes, submitOff, resumed, left, leftText },
        );
        await page.keyboard.press('Escape');
      });

      // A review opened before the pause must not take the workflow live on a paused agent.
      await step('20 approving a publish review in Reviews while its agent is paused is refused and the task stays open', async () => {
        const { payee, flowPath } = payeeCase;
        const P = await as(PRIYA);
        const read = (await (await fetch(`${agents}${flowPath}`, { headers: J })).json()).data;
        const ask = { baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest, note: 'Adds the reason' };
        const review = (await (await fetch(`${agents}${flowPath}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify(ask) })).json()).data;
        const paused = await fetch(`${agents}/v1/agents/${payee.id}/paused`, { method: 'POST', headers: P, body: JSON.stringify({ paused: true }) });
        const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
        await maya.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(review.id)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const bar = maya.getByTestId('task-bar');
        await bar.getByTestId('review-approve').waitFor({ timeout: 60_000 });
        await bar.getByTestId('review-approve').click();
        const toast = maya.locator('[data-sonner-toast]', { hasText: `Couldn’t record the decision on ${review.id}` });
        await toast.waitFor({ state: 'visible', timeout: 30_000 });
        const said = (await toast.innerText()).includes('Payee checker (uc-761) is paused. Resume it to publish.');
        const got = await (await fetch(`${agents}/reviews/${encodeURIComponent(review.id)}`, { headers: M })).json();
        const after = got?.data ?? got;
        const stillOffered = await bar.getByTestId('review-approve').count();
        const live = (await (await fetch(`${agents}${flowPath}`, { headers: J })).json()).data?.liveVersion;
        await maya.close();
        check(
          '20 approving a publish review in Reviews while its agent is paused is refused and the task stays open',
          review?.status === 'pending' && paused.status === 200 && said && after?.status === 'pending' && stillOffered === 1 && live === read.liveVersion,
          { review: review?.status, paused: paused.status, said, after: after?.status, stillOffered, live, wasLive: read.liveVersion },
        );
      });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, agentsEnv: { OPS_REGISTRY_AUTO_APPROVE: 'false' } },
);

finish();
