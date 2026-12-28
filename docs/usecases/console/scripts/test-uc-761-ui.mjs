// uc-761 a builder edits a workflow that saves itself, publishes it past its problems and compares its versions, ui
// layer: docs/usecases/console/workflow-drafts-and-versions.md. Signed in through platform-service: James (builder)
// edits, Priya (admin) saves on an old copy through the API, Maya approves reviews, Ravi (viewer) only looks.
import { approvePublishRequest, check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { agentInWorkflow, editorOn, isSave, limitWorkflow, posOf, step, until } from '../../lib/workflow_editor.mjs';
import { JAMES, MAYA, PASSWORD, PRIYA, agents, as, publishReviewOn } from '../../lib/workflow_ui.mjs';

const RAVI = 'r.menon@harborpine.example';
const ID = `uc761_${Math.random().toString(36).slice(2, 6)}`;
const WORKFLOW = limitWorkflow(ID, 'Card limit change (uc-761)');
const path = `/v1/workflows/definitions/${ID}`;
const view = async (h) => (await (await fetch(`${agents}${path}`, { headers: h })).json()).data;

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
      const { saves, state, open, settled, onScreen, stepCard, dragStep, stored, restore } = editorOn(page, { consoleUrl, agents, headers: J, id: ID });
      const settings = async (parameters) => {
        await page.locator('[data-testid="definition-node"]', { hasText: 'Note the new limit' }).click();
        await page.getByTestId('step-sheet').waitFor();
        if (!(await page.getByTestId('definition-node-parameters').isVisible())) await page.getByTestId('definition-node-all-settings').click();
        await page.getByTestId('definition-node-parameters').fill(JSON.stringify(parameters));
      };
      const saved = () => state().getByText(/Saved/).waitFor({ timeout: 30_000 });
      const drawnShift = async () => {
        const drawn = await onScreen();
        return (drawn.find((n) => n.name.includes('Done'))?.y ?? 0) - (drawn.find((n) => n.name.includes('Limit asked'))?.y ?? 0);
      };
      await open();

      await step('1 Save is in the menu as Save now and disabled; nothing saved yet; no problems', async () => {
        const text = (await state().innerText()).trim();
        const chip = (await page.getByTestId('definition-problems').innerText()).trim();
        // The row has no Save button; Save now is in the More actions menu, disabled while nothing waits.
        const inRow = await page.getByTestId('definition-save').count();
        const opened = await page.getByTestId('definition-more').click({ timeout: 8_000 }).then(() => true, () => false);
        const item = page.getByTestId('definition-save-menu');
        const label = opened && (await item.isVisible()) ? (await item.innerText()).trim() : null;
        const disabled = label !== null && (await item.getAttribute('data-disabled')) !== null;
        await page.keyboard.press('Escape');
        check('1 Save is in the menu as Save now and disabled; nothing saved yet; no problems', inRow === 0 && /^Save now$/.test(label ?? '') && disabled && saves.length === 0 && text === 'Saved' && chip === 'No problems', { inRow, label, disabled, text, chip, saves: saves.length });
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

      await step('4 leaving by a link right after a canvas change leaves with the change stored', async () => {
        const shiftOf = (d) => d.nodes.find((n) => n.id === 'done').position.y - d.nodes.find((n) => n.id === 'start').position.y;
        const before = shiftOf((await view(J)).workingCopy.definition);
        await page.keyboard.press('Escape');
        const drawnBefore = await drawnShift();
        await dragStep('Done', 160);
        // Straight away, well inside the 3 s idle wait, with no field to leave: the save has to come from leaving.
        await page.locator('a[href="/build/workflows"]').first().click();
        const left = await until(async () => new URL(page.url()).pathname === '/build/workflows', 'the page to change', 8_000).then(() => true, () => false);
        const asked = await page.getByTestId('leave-guard').count();
        const kept = await until(async () => shiftOf((await view(J)).workingCopy.definition) !== before, 'the move to be stored', 5_000).then(() => true, () => false);
        // Read back through the page too: opened afresh, the canvas draws the step where it was put.
        await open();
        const drawnAfter = await drawnShift();
        check('4 leaving by a link right after a canvas change leaves with the change stored', left && !asked && kept && Math.abs(drawnAfter - drawnBefore) > 20, { left, asked, kept, drawnBefore, drawnAfter });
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
        await until(async () => (await view(J)).liveVersion === 3);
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

      // A review opened before the pause must not take the workflow live on a paused agent.
      await step('20 approving a publish review in Reviews while its agent is paused is refused and the task stays open', async () => {
        const { agent: payee, flowPath, saveCopy } = await agentInWorkflow({ agents, headers: J, names: { agent: 'Payee checker (uc-761)', flowId: `${ID}_payee`, flow: 'New payee check (uc-761)' }, approve: (asked) => approvePublishRequest(asked, M) });
        const saved = await saveCopy({ limit: '$.input.limit', reason: '$.input.reason' });
        if (saved !== 200) throw new Error(`setup: the working copy was not stored: ${saved}`);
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
        // An admin who did not make the agent starts it again from its page.
        const admin = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
        await admin.goto(`${consoleUrl}/build/agents/${payee.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByRole('button', { name: 'More actions' }).click();
        await admin.getByRole('menuitem', { name: /Resume agent/ }).click();
        await admin.getByText('Resumed Payee checker (uc-761)').waitFor({ state: 'visible', timeout: 30_000 });
        const resumed = (await (await fetch(`${agents}/v1/agents/${payee.id}`, { headers: P })).json()).data?.paused === false;
        await admin.close();
        check(
          '20 approving a publish review in Reviews while its agent is paused is refused and the task stays open',
          review?.status === 'pending' && paused.status === 200 && said && after?.status === 'pending' && stillOffered === 1 && live === read.liveVersion && resumed,
          { review: review?.status, paused: paused.status, said, after: after?.status, stillOffered, live, wasLive: read.liveVersion, resumed },
        );
      });

      // A calm autosave: a save follows a person leaving a field, or 3 seconds with no change, and never a draft equal to
      // the stored copy. Each step restores the stored copy through the API, opens the page afresh and counts only the
      // saves the page sent. These checks carry no step number: the doc's table has no row for them.
      await page.setViewportSize({ width: 1440, height: 1000 });
      // "Saves nothing" has no event to wait for, so those checks watch for one idle period (3 s) plus a margin. Every
      // check that expects a save waits on the save itself instead.
      const IDLE_MS = 3600;
      const baseline = await stored();
      const settle = settled;

      // Back is its own path: the page's extra history entry answers it, not a link click.
      await step('calm 7 pressing Back right after a canvas change leaves with the change stored', async () => {
        await restore(baseline);
        await page.goto(`${consoleUrl}/build/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await open();
        await dragStep('Done', 160);
        await page.goBack();
        const left = await until(async () => new URL(page.url()).pathname === '/build/workflows', 'the page to change', 8_000).then(() => true, () => false);
        const asked = await page.getByTestId('leave-guard').count();
        const kept = await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the move to be stored', 5_000).then(() => true, () => false);
        check('calm 7 pressing Back right after a canvas change leaves with the change stored', left && !asked && kept, { left, asked, kept, url: page.url() });
        // A page that stayed on, asking, still holds its change: let it land so the next step starts from a quiet page.
        if (!left) {
          if (asked) await page.getByTestId('leave-guard-keep').click();
          await settled();
        }
      });

      // A save that cannot go through: the page cannot keep the change, so it asks, and Discard really drops it.
      await step('calm 8 when the save fails, Back asks to Save and leave or Discard, and Discard drops the change', async () => {
        await restore(baseline);
        await page.goto(`${consoleUrl}/build/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await open();
        if (posOf(await stored(), 'done') !== posOf(baseline, 'done')) throw new Error(`the stored copy was not put back before the step: ${posOf(await stored(), 'done')}`);
        await page.route(/\/working-copy/, (route) => (route.request().method() === 'PUT' ? route.abort() : route.continue()));
        try {
          await dragStep('Done', 160);
          await page.goBack();
          const dialog = page.getByTestId('leave-guard');
          const asked = await dialog.waitFor({ timeout: 10_000 }).then(() => true, () => false);
          const offers = asked ? { saveAndLeave: await dialog.getByRole('button', { name: 'Save and leave' }).count(), discard: await dialog.getByTestId('leave-guard-discard').count() } : null;
          if (asked) await dialog.getByTestId('leave-guard-discard').click();
          const left = await until(async () => new URL(page.url()).pathname === '/build/workflows', 'the page to change', 8_000).then(() => true, () => false);
          await page.waitForTimeout(IDLE_MS);
          const storedDone = posOf(await stored(), 'done');
          const unchanged = storedDone === posOf(baseline, 'done');
          check('calm 8 when the save fails, Back asks to Save and leave or Discard, and Discard drops the change', asked && offers.saveAndLeave === 1 && offers.discard === 1 && left && unchanged, { asked, offers, left, unchanged, storedDone, baselineDone: posOf(baseline, 'done') });
        } finally {
          await page.unroute(/\/working-copy/);
        }
      });

      await step('calm 9 a change made while a save is in flight on a hidden tab is still saved', async () => {
        await restore(baseline);
        await open();
        let held = 0;
        let release;
        const gate = new Promise((r) => (release = r));
        await page.route(/\/working-copy/, async (route) => {
          if (route.request().method() === 'PUT' && (held += 1) === 1) await gate;
          await route.continue();
        });
        try {
          await dragStep('Done', 160);
          await until(async () => held >= 1, 'the first save to be on its way', 10_000);
          // The newer change, made while the first save is held in flight; then the tab goes to the background.
          await dragStep('Limit asked', 160);
          await page.evaluate(() => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
            document.dispatchEvent(new Event('visibilitychange'));
          });
          const releasedAt = Date.now();
          release();
          // The idle wait is 3 s; a hidden tab must not leave the newer change waiting for it.
          const stored2 = await until(async () => posOf(await stored(), 'start') !== posOf(baseline, 'start'), 'the newer change to be stored', 2_200).then(() => true, () => false);
          const first = posOf(await stored(), 'done') !== posOf(baseline, 'done');
          check('calm 9 a change made while a save is in flight on a hidden tab is still saved', stored2 && first, { newerStoredWithin2200ms: stored2, firstStored: first, waitedMs: Date.now() - releasedAt, saves: held });
        } finally {
          release();
          await page.unroute(/\/working-copy/);
          await page.evaluate(() => delete document.visibilityState);
          await settle();
        }
      });

      // The same in a visible tab: the newer change waits for the 3 s timer, which must name the first save's copy, not the
      // one read before it, or the server refuses it as stale and the canvas never sends it again.
      await step('calm 10 a change made while a save is in flight, sent by the timer, saves on top of the first save', async () => {
        await restore(baseline);
        await open();
        let held = 0;
        let release;
        const gate = new Promise((r) => (release = r));
        const answers = [];
        const noted = (r) => isSave(r.request()) && answers.push(r.status());
        page.on('response', noted);
        await page.route(/\/working-copy/, async (route) => {
          if (route.request().method() === 'PUT' && (held += 1) === 1) await gate;
          await route.continue();
        });
        try {
          await dragStep('Done', 160);
          await until(async () => held >= 1, 'the first save to be on its way', 10_000);
          await dragStep('Limit asked', 160);
          release();
          // The newer change goes with the next idle wait (3 s) after the first save lands.
          const stored2 = await until(async () => posOf(await stored(), 'start') !== posOf(baseline, 'start'), 'the newer change to be stored', 8_000).then(() => true, () => false);
          const first = posOf(await stored(), 'done') !== posOf(baseline, 'done');
          check('calm 10 a change made while a save is in flight, sent by the timer, saves on top of the first save', stored2 && first && answers.every((s) => s === 200) && answers.length === 2, { newerStored: stored2, firstStored: first, answers });
        } finally {
          release();
          page.off('response', noted);
          await page.unroute(/\/working-copy/);
          await settle();
        }
      });

      // Leaving with the save still on its way: the page waits for the save, asks nothing, and goes once it returns 200.
      await step('calm 11 leaving while a good save is in flight waits for it and leaves with no question', async () => {
        await restore(baseline);
        await page.goto(`${consoleUrl}/build/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await open();
        let held = 0;
        let release;
        const gate = new Promise((r) => (release = r));
        const answers = [];
        const noted = (r) => isSave(r.request()) && answers.push(r.status());
        page.on('response', noted);
        const atList = () => new URL(page.url()).pathname === '/build/workflows';
        await page.route(/\/working-copy/, async (route) => {
          if (route.request().method() === 'PUT' && (held += 1) === 1) await gate;
          await route.continue();
        });
        try {
          await dragStep('Done', 160);
          // The click starts the save; the save is held at the browser's edge, so the page is leaving mid-save.
          await page.locator('a[href="/build/workflows"]').first().click();
          await until(async () => held >= 1, 'the save to be on its way', 10_000);
          // Absence: while the save has not returned, the page neither asks nor goes; there is no event to wait for.
          await page.waitForTimeout(1500);
          const askedWhileHeld = await page.getByTestId('leave-guard').count();
          const wentEarly = atList();
          release();
          const left = await until(async () => atList(), 'the page to leave', 8_000).then(() => true, () => false);
          const asked = await page.getByTestId('leave-guard').count();
          const kept = await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the move to be stored', 5_000).then(() => true, () => false);
          check('calm 11 leaving while a good save is in flight waits for it and leaves with no question', askedWhileHeld === 0 && !wentEarly && left && asked === 0 && kept && answers.join() === '200', { askedWhileHeld, wentEarly, left, asked, kept, answers });
        } finally {
          release();
          page.off('response', noted);
          await page.unroute(/\/working-copy/);
          if (!atList()) await settled();
        }
      });

      // A save that failed, then a person presses Save and leave: the next save goes through and the page goes.
      await step('calm 12 after a failed save, Save and leave sends it again and leaves with the change stored', async () => {
        await restore(baseline);
        await page.goto(`${consoleUrl}/build/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await open();
        let puts = 0;
        const answers = [];
        const noted = (r) => isSave(r.request()) && answers.push(r.status());
        page.on('response', noted);
        await page.route(/\/working-copy/, async (route) => {
          if (route.request().method() === 'PUT' && (puts += 1) === 1) return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal_error', message: 'The save failed.' } }) });
          return route.continue();
        });
        try {
          await dragStep('Done', 160);
          await page.locator('a[href="/build/workflows"]').first().click();
          const dialog = page.getByTestId('leave-guard');
          const asked = await dialog.waitFor({ timeout: 10_000 }).then(() => true, () => false);
          const offered = asked ? await dialog.getByTestId('leave-guard-save').count() : 0;
          if (offered) await dialog.getByTestId('leave-guard-save').click();
          const left = await until(async () => new URL(page.url()).pathname === '/build/workflows', 'the page to leave', 8_000).then(() => true, () => false);
          const kept = await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the move to be stored', 5_000).then(() => true, () => false);
          check('calm 12 after a failed save, Save and leave sends it again and leaves with the change stored', asked && offered === 1 && left && kept && answers.join() === '500,200', { asked, offered, left, kept, answers });
          if (asked && !left) await dialog.getByTestId('leave-guard-keep').click().catch(() => undefined);
        } finally {
          page.off('response', noted);
          await page.unroute(/\/working-copy/);
        }
      });

      // Drag and selection: the step follows the pointer from the first pixel; a press whose furthest point stays under
      // 4 px is a click; Command-click and a Shift box select several steps that move together in one save.
      const yOfDone = async () => (await onScreen()).find((n) => n.name.includes('Done')).y;
      const frame = () => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => r(undefined))));
      for (const px of [4, 6]) {
        await step(`calm 13c a ${px} px drag keeps the step within 1 px of the pointer at every move, then saves once`, async () => {
          await restore(baseline);
          await open();
          await settle();
          const before = saves.length;
          const box = await stepCard('Done').boundingBox();
          const was = await yOfDone();
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          const follow = [];
          for (let i = 1; i <= px; i += 1) {
            await page.mouse.move(box.x + 40, box.y + 12 + i);
            await frame();
            follow.push(Math.round(((await yOfDone()) - was) * 10) / 10);
          }
          const early = saves.length - before;
          await page.mouse.up();
          await until(async () => saves.length > before, 'the save after release', 10_000).catch(() => undefined);
          await settle();
          await page.waitForTimeout(IDLE_MS);
          const within = follow.every((d, i) => Math.abs(d - (i + 1)) <= 1);
          const smooth = follow.every((d, i) => Math.abs(d - (i ? follow[i - 1] : 0)) <= 2);
          check(`calm 13c a ${px} px drag keeps the step within 1 px of the pointer at every move, then saves once`, within && smooth && early === 0 && saves.length - before === 1, { follow, early, saves: saves.length - before });
        });
      }

      await step('calm 13c2 a checks answer that lands in the middle of a 6 px drag leaves the step under the pointer', async () => {
        // A workflow with no working copy yet reads its checks once on open (POST /workflows/definitions/validate).
        const DRAG_ID = `${ID}_held`;
        const made = await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: { ...WORKFLOW, id: DRAG_ID } }) });
        if (!made.ok) throw new Error(`the second workflow was not stored: ${made.status}`);
        const doneY = async () => {
          const v = (await (await fetch(`${agents}/v1/workflows/definitions/${DRAG_ID}`, { headers: J })).json()).data;
          return (v.workingCopy?.definition ?? v.definition).nodes.find((n) => n.id === 'done').position.y;
        };
        const y0 = await doneY();
        let release;
        const held = new Promise((r) => (release = r));
        let asked = false;
        await page.route(/\/workflows\/definitions\/validate/, async (route) => {
          asked = true;
          await held;
          await route.continue();
        });
        try {
          await page.goto(`${consoleUrl}/build/workflows/definitions/${DRAG_ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
          await until(async () => asked, 'the checks read to be held', 15_000);
          await page.waitForTimeout(500);
          const before = saves.length;
          const was = await yOfDone();
          const box = await stepCard('Done').boundingBox();
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          for (let i = 1; i <= 6; i += 1) await page.mouse.move(box.x + 40, box.y + 12 + i);
          await frame();
          const underPointer = (await yOfDone()) - was;
          // The held answer lands now, with the button still down.
          const answered = page.waitForResponse((r) => /\/workflows\/definitions\/validate/.test(r.url()), { timeout: 15_000 }).catch(() => undefined);
          release();
          await answered;
          await frame();
          await page.waitForTimeout(400);
          const afterAnswer = (await yOfDone()) - was;
          await page.mouse.up();
          await until(async () => saves.length > before, 'the save after release', 10_000).catch(() => undefined);
          await settle();
          await page.waitForTimeout(IDLE_MS);
          // The stored position is in canvas units; the canvas draws it at its zoom, so the move on screen is stored * zoom.
          const zoom = await page.locator('.react-flow__viewport').evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).a);
          const stored = (await doneY()) - y0;
          const storedOnScreen = stored * zoom;
          check('calm 13c2 a checks answer that lands in the middle of a 6 px drag leaves the step under the pointer', Math.abs(underPointer - 6) <= 1 && Math.abs(afterAnswer - 6) <= 1 && Math.abs(storedOnScreen - 6) <= 1 && saves.length - before === 1, { underPointer, afterAnswer, stored, zoom, storedOnScreen, saves: saves.length - before });
        } finally {
          release();
          await page.unroute(/\/workflows\/definitions\/validate/);
        }
      });

      await step('calm 13d a click and a slip open the panel and save nothing, and leave no undo step', async () => {
        await restore(baseline);
        await open();
        await settle();
        const sheet = page.getByTestId('step-sheet');
        // A real move first, so an undo has something to take back.
        await dragStep('Done', 80);
        await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the move to be stored', 10_000);
        await settle();
        const moved = posOf(await stored(), 'done');
        const at = await yOfDone();
        const before = saves.length;
        const box = await stepCard('Done').boundingBox();
        const press = async (path) => {
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          for (const [dx, dy] of path) await page.mouse.move(box.x + 40 + dx, box.y + 12 + dy);
          await page.mouse.up();
        };
        // A plain click, then a slip whose furthest point is 3 px: out to 3 and back to 1.
        await press([]);
        const clickOpened = await sheet.waitFor({ timeout: 3_000 }).then(() => true, () => false);
        await page.keyboard.press('Escape');
        await sheet.waitFor({ state: 'hidden', timeout: 5_000 }).catch(() => undefined);
        await press([[0, 2], [0, 3], [0, 1]]);
        const slipOpened = await sheet.waitFor({ timeout: 3_000 }).then(() => true, () => false);
        const slipAt = await yOfDone();
        await page.waitForTimeout(IDLE_MS);
        const sent = saves.length - before;
        await page.keyboard.press('Escape');
        await sheet.waitFor({ state: 'hidden', timeout: 5_000 }).catch(() => undefined);
        // One undo takes back the real move, not a move made by the click or the slip.
        await page.getByTestId('definition-canvas').focus();
        await page.keyboard.press('Control+z');
        const undone = await until(async () => posOf(await stored(), 'done') === posOf(baseline, 'done'), 'the undo to be stored', 10_000).then(() => true, () => false);
        check('calm 13d a click and a slip open the panel and save nothing, and leave no undo step', clickOpened && slipOpened && sent === 0 && Math.abs(slipAt - at) <= 0.5 && undone, { clickOpened, slipOpened, sent, at, slipAt, moved, undone });
      });

      await step('calm 13e a press that went 5 px and came back to 2 px moves the step 2 px and saves once', async () => {
        await restore(baseline);
        await open();
        await settle();
        const before = saves.length;
        const box = await stepCard('Done').boundingBox();
        const was = await yOfDone();
        await page.mouse.move(box.x + 40, box.y + 12);
        await page.mouse.down();
        for (const dy of [1, 2, 3, 4, 5, 4, 3, 2]) await page.mouse.move(box.x + 40, box.y + 12 + dy);
        await page.mouse.up();
        await until(async () => saves.length > before, 'the save after release', 10_000).catch(() => undefined);
        await settle();
        await page.waitForTimeout(IDLE_MS);
        const shifted = (await yOfDone()) - was;
        const opened = await page.getByTestId('step-sheet').count();
        check('calm 13e a press that went 5 px and came back to 2 px moves the step 2 px and saves once', Math.abs(shifted - 2) <= 1 && saves.length - before === 1 && opened === 0, { shifted, saves: saves.length - before, opened });
      });

      const NAMES = ['Limit asked', 'Note the new limit', 'Done'];
      const IDS = ['start', 'note', 'done'];
      const groupMove = async (select, zoomedOut) => {
        await restore(baseline);
        await open();
        await settle();
        if (zoomedOut) {
          await page.getByTestId('definition-canvas').focus();
          await page.keyboard.press('-');
          await page.keyboard.press('-');
          await page.waitForTimeout(600);
        }
        await select();
        const selected = await page.locator('.react-flow__node.selected').count();
        const panel = await page.getByTestId('step-sheet').count();
        const was = await onScreen();
        const before = saves.length;
        const box = await stepCard('Done').boundingBox();
        await page.mouse.move(box.x + 40, box.y + 12);
        await page.mouse.down();
        await page.mouse.move(box.x + 40, box.y + 12 + 80, { steps: 8 });
        await page.mouse.up();
        await until(async () => saves.length > before, 'the group save', 10_000).catch(() => undefined);
        await settle();
        await page.waitForTimeout(1_000);
        const now = await onScreen();
        const shifts = NAMES.map((n) => Math.round((now.find((x) => x.name.includes(n)).y - was.find((x) => x.name.includes(n)).y) * 10) / 10);
        const after = await stored();
        const storedShifts = IDS.map((id) => after.nodes.find((n) => n.id === id).position.y - baseline.nodes.find((n) => n.id === id).position.y);
        const same = (list) => Math.max(...list) - Math.min(...list) <= 1;
        const kept = await page.locator('.react-flow__node.selected').count();
        return { ok: selected === 3 && panel === 0 && same(shifts) && same(storedShifts) && shifts[0] > 20 && saves.length - before === 1 && kept === 3, detail: { selected, panel, shifts, storedShifts, saves: saves.length - before, kept } };
      };
      const metaClickAll = async () => {
        for (const n of NAMES) await stepCard(n).click({ modifiers: ['ControlOrMeta'], timeout: 5_000 }).catch(() => undefined);
      };
      const shiftBox = async () => {
        const boxes = await Promise.all(NAMES.map((n) => stepCard(n).boundingBox()));
        const left = Math.min(...boxes.map((b) => b.x)) - 20;
        const top = Math.min(...boxes.map((b) => b.y)) - 40;
        const right = Math.max(...boxes.map((b) => b.x + b.width)) + 20;
        const bottom = Math.max(...boxes.map((b) => b.y + b.height)) + 30;
        await page.keyboard.down('Shift');
        await page.mouse.move(left, top);
        await page.mouse.down();
        await page.mouse.move(right, bottom, { steps: 10 });
        await page.mouse.up();
        await page.keyboard.up('Shift');
      };
      for (const zoomedOut of [false, true]) {
        const at = zoomedOut ? 'zoomed out' : 'at the opening zoom';
        await step(`calm 13f Command-click on three steps selects them, opens no panel, and one drag moves all three in one save, ${at}`, async () => {
          const r = await groupMove(metaClickAll, zoomedOut);
          check(`calm 13f Command-click on three steps selects them, opens no panel, and one drag moves all three in one save, ${at}`, r.ok, r.detail);
        });
        await step(`calm 13g a Shift box selects three steps, opens no panel, and one drag moves all three in one save, ${at}`, async () => {
          const r = await groupMove(shiftBox, zoomedOut);
          check(`calm 13g a Shift box selects three steps, opens no panel, and one drag moves all three in one save, ${at}`, r.ok, r.detail);
        });
      }

      await step('calm 17 Save now in the menu and Cmd/Ctrl+S each save a waiting change at once', async () => {
        await restore(baseline);
        await open();
        await settle();
        const sentWithin = async (from, ms) => until(async () => saves.length > from, 'a save', ms).then(() => true, () => false);
        // Well inside the 3 s idle wait, so only the shortcut or the menu item can have sent it.
        let before = saves.length;
        await dragStep('Done', 80);
        await page.getByTestId('definition-canvas').focus();
        await page.keyboard.press('ControlOrMeta+s');
        const byKey = await sentWithin(before, 1500);
        await settled();
        before = saves.length;
        await dragStep('Done', 40);
        const opened = await page.getByTestId('definition-more').click({ timeout: 8_000 }).then(() => true, () => false);
        const item = page.getByTestId('definition-save-menu');
        const enabled = opened && (await item.isVisible()) && (await item.getAttribute('data-disabled')) === null;
        if (enabled) await item.click();
        const byMenu = await sentWithin(before, 1500);
        await settled();
        check('calm 17 Save now in the menu and Cmd/Ctrl+S each save a waiting change at once', byKey && enabled && byMenu, { byKey, opened, enabled, byMenu });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, agentsEnv: { OPS_REGISTRY_AUTO_APPROVE: 'false' } },
);

finish();
