// uc-968 a failed run continues on the fixed workflow version, ui layer:
// docs/usecases/agents-service/a-failed-run-continues-on-the-fixed-version.md.
// James publishes version 1 (refunds over 100 fail) and a refund of 250 fails. He publishes version 2 (limit 1,000);
// on the failed run's page Retry from the failed step now offers the live version, and choosing it ends the run Approved on version 2.
// Platform sign-in, no model call.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD, as, saveAndPublish, settled, start } from '../../lib/workflow_ui.mjs';

const TAG = Math.random().toString(36).slice(2, 6);
const ID = `uc968_refund_limit_${TAG}`;
const source = (limit) => `
schemaVersion: 2
id: ${ID}
name: Refund limit uc-968 ${TAG}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request}
  - {id: fields, type: ops.data.set, typeVersion: 1, name: Fields, parameters: {values: {amount: $.input.amount}}}
  - {id: big, type: ops.flow.if, typeVersion: 1, name: Big, parameters: {conditions: [{left: $.nodes.fields.out.amount, op: gt, right: ${limit}}]}}
  - {id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {outcome: approved}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: Failed, parameters: {outcome: over_limit, result: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: fields, port: in}}
  - {from: {node: fields, port: out}, to: {node: big, port: in}}
  - {from: {node: big, port: "false"}, to: {node: approved, port: in}}
  - {from: {node: big, port: "true"}, to: {node: failed, port: in}}
`;

await withUiStack(
  async (consoleUrl, stack) => {
    const J = await as(JAMES);
    const first = await saveAndPublish(J, source(100));
    if (!first.live) throw new Error(`version 1 did not go live: ${JSON.stringify({ saved: first.saved, asked: first.asked }).slice(0, 600)}`);
    await stack.startWorker();
    const runId = await start(J, ID, { amount: 250 }, { mode: 'live' });
    const failed = await settled(J, runId);
    check('0 the run fails on version 1', first.live && failed?.status === 'failed' && failed?.version === 1, { live: first.live, status: failed?.status });
    const second = await saveAndPublish(J, source(1000));
    check('1 the fixed workflow goes live as version 2', second.live, second.asked);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await page.goto(`${consoleUrl}/workflows/runs/${runId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const button = page.getByTestId('run-redrive');
      await button.waitFor({ timeout: 60_000 });
      const label = (await button.innerText()).trim();
      const title = await button.getAttribute('title');
      const body = await page.locator('body').innerText();
      check('1a a failed run offers Retry, titled "Retry from the failed step", and no screen text says Redrive', /^Retry$/.test(label) && title === 'Retry from the failed step' && !/redrive|redriv/i.test(body), { label, title });
      await button.click({ timeout: 60_000 });
      const live = page.getByTestId('run-redrive-live');
      const offered = await live.waitFor({ timeout: 15_000 }).then(() => true, () => false);
      check('2 Retry offers the live version beside the one the run started on', offered && (await page.getByTestId('run-redrive-pinned').count()) === 1, { offered });
      // The run is already Failed before the choice, so wait for the redrive's answer, then for the badge to move on.
      const sent = offered
        ? await Promise.all([page.waitForResponse((r) => r.url().includes(`/runs/${runId}/redrive`), { timeout: 30_000 }), live.click()]).then(([r]) => r.status(), () => 0)
        : 0;
      const badge = page.getByTestId('run-status');
      const moved = await badge.filter({ hasText: /succeeded|done|approved/i }).waitFor({ timeout: 120_000 }).then(() => true, () => false);
      const done = await settled(J, runId);
      check(
        '3 the run continues on version 2 and ends Approved',
        sent === 200 && moved && done?.status === 'succeeded' && done?.version === 2 && done?.outcome === 'approved',
        { redrive: sent, badge: (await badge.innerText()).trim(), status: done?.status, version: done?.version, outcome: done?.outcome },
      );
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
