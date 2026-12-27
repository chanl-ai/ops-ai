// uc-964, ui layer: docs/usecases/agents-service/a-workflow-step-waits-for-its.md. James's workflow step asks an agent
// whose builder turned plan review on: the run waits at the step, James reads it waiting and finds the plan in Human
// Tasks, approves it at 1440 wide, and the run goes on and ends done. A second run is rejected at 390 wide: the step takes
// its error port and the run page shows the reason. Platform sign-in, the fake model's plan rule, a workflow worker.
import { AGENTS_PORT, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, as, readRunPage, saveAndPublish, settled, start, until } from '../../lib/workflow_ui.mjs';

const RUN = Math.random().toString(36).slice(2, 7);
const WF = `uc964_dispute_${RUN}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const call = async (method, url, headers, body) => {
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
};

/** Which decision form the review page shows: the approve and reject buttons, or the options of a step's own review. */
async function formOf(page) {
  const buttons = page.getByTestId('review-decision-form');
  const options = page.getByTestId('option-decision-form');
  await Promise.race([buttons.waitFor({ timeout: 60_000 }), options.waitFor({ timeout: 60_000 })]).catch(() => undefined);
  return (await buttons.count()) ? 'buttons' : (await options.count()) ? 'options' : 'none';
}

/**
 * What a person who may not decide sees on the review page: the line that says who decides, and how many decision
 * forms. The line is waited for first, so a page that never loads does not read as "no form".
 */
async function refusedOf(page) {
  const shown = await page.getByTestId('review-decided-by').first().waitFor({ timeout: 120_000 }).then(() => true, () => false);
  const forms = (await page.getByTestId('review-decision-form').count()) + (await page.getByTestId('option-decision-form').count());
  return { shown, forms };
}

/** Decides the open plan review as the signed-in person; a reject carries its reason. */
async function decide(page, option, reason) {
  const form = await formOf(page);
  const sent = page.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
  if (form === 'buttons') {
    const button = page.getByTestId(option === 'approve' ? 'review-approve' : 'review-reject');
    if (!(await button.isEnabled().catch(() => false))) return { status: 0, form };
    if (reason) await page.locator('#decision-reason').fill(reason);
    await button.click();
  } else if (form === 'options') {
    const wanted = option === 'approve' ? /approv/i : /reject|declin/i;
    const names = await page.locator('[data-testid^="option-"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-testid')));
    const pick = names.find((n) => /^option-[a-z]+$/i.test(n ?? '') && wanted.test(n ?? ''));
    if (!pick) return { status: 0, form, names };
    await page.getByTestId(pick).click();
    if (reason) await page.getByTestId('option-reason').fill(reason);
    await page.getByTestId('decide').click();
  } else {
    return { status: 0, form };
  }
  const res = await sent;
  return { status: res?.status() ?? 0, form };
}

await withUiStack(
  async (consoleUrl, stack) => {
    await stack.startWorker();
    const J = await as(JAMES);
    const made = (await call('POST', `${agents}/v1/agents`, J, { name: `Dispute desk ${RUN}`, role: 'Answers card disputes' })).data;
    const view = (await call('GET', `${agents}/v1/agents/${made.id}/spec`, J)).data;
    const spec = { ...view.spec, loop: { kind: 'plan_execute', reviewPlan: true } };
    const saved = (await call('PUT', `${agents}/v1/agents/${made.id}/spec`, J, { spec, baseVersion: view.version, baseDigest: view.digest })).data;
    await call('POST', `${agents}/v1/agents/${made.id}/publish-requests`, J, { version: saved?.version });
    const live = await saveAndPublish(J, {
      schemaVersion: 2,
      id: WF,
      name: `Dispute reply ${RUN}`,
      nodes: [
        { id: 'start', type: 'ops.trigger.request', typeVersion: 1, parameters: {} },
        { id: 'reply', type: 'ops.ai.agent', typeVersion: 1, name: 'Draft the reply', parameters: { agent: made.id, prompt: 'Draft a reply.', input: { text: '$.input.body' } } },
        { id: 'done', type: 'ops.flow.end', typeVersion: 1, parameters: { outcome: 'done' } },
        { id: 'failed', type: 'ops.flow.end', typeVersion: 1, parameters: { outcome: 'failed' } },
      ],
      connections: [
        { from: { node: 'start', port: 'payload' }, to: { node: 'reply', port: 'in' } },
        { from: { node: 'reply', port: 'ok' }, to: { node: 'done', port: 'in' } },
        { from: { node: 'reply', port: 'error' }, to: { node: 'failed', port: 'in' } },
      ],
    });
    check('setup: the agent with plan review and the workflow that asks it are live', live.live && saved?.version !== undefined, { saved: live.saved.status, asked: live.asked.status });
    const input = { body: 'UC955-PLAN A card payment I did not make.' };
    // The plan's review is the run's own step id: <run>:<node>:<iteration>, as the waiting step's payload names it.
    const reviewOf = (run) => run?.waiting?.payload?.review_id ?? `${run?.id}:reply:1`;
    const sideways = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      const first = await start(J, WF, input, { mode: 'live' });
      const waiting = await settled(J, first, { orWaiting: true });
      check('2 the run waits at the agent step', waiting?.status === 'waiting' && waiting.steps?.find((s) => s.nodeId === 'reply')?.status === 'waiting', { status: waiting?.status });

      // James started the run, so he reads it and its plan but is offered no decision: the review answers canDecide
      // false for him, by the checks its decision route runs (can_decide in agents-service's hitl_facade.py), and the
      // page says who decides instead. Maya, the team's reviewer, decides.
      const reads = [];
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await james.setViewportSize({ width, height });
        await maya.setViewportSize({ width, height });
        const run = await readRunPage(james, consoleUrl, first);
        await james.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(reviewOf(waiting))}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const own = await refusedOf(james);
        await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(reviewOf(waiting))}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const form = await formOf(maya);
        await maya.getByTestId('task-details-toggle').click({ timeout: 5_000 }).catch(() => undefined);
        await maya.getByTestId('task-technical-toggle').click({ timeout: 5_000 }).catch(() => undefined);
        const plan = (await maya.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ');
        reads.push({ width, status: run.status, own, form, plan: plan.includes('Read the customer'), shown: plan.slice(plan.lastIndexOf('Approve the plan'), plan.lastIndexOf('Approve the plan') + 1500), sideways: Math.max(await sideways(james), await sideways(maya)) });
      }
      check('3 James reads the run waiting, and its plan is a task for Maya to decide in Human Tasks, at 1440 and 390', reads.every((r) => /waiting/i.test(r.status) && r.form !== 'none' && r.sideways <= 0), reads.map(({ shown, ...r }) => r));
      check('3 James, who started the run, reads who decides and is offered no decision on his own request', reads.every((r) => r.own.shown && r.own.forms === 0), reads.map(({ width, own }) => ({ width, ...own })));
      check('3 the task shows the plan\'s steps, so the person deciding can read what they approve', reads.every((r) => r.plan), reads.map((r) => r.shown));

      await maya.setViewportSize({ width: 1440, height: 1000 });
      await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(reviewOf(waiting))}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const approved = await decide(maya, 'approve');
      const done = await settled(J, first);
      check('5 Maya approves at 1440, the step goes on and the run ends done', approved.status === 200 && done?.outcome === 'done', { decided: approved.status, outcome: done?.outcome });

      const second = await start(J, WF, input, { mode: 'live' });
      const held = await settled(J, second, { orWaiting: true });
      const why = 'The reply must not promise a refund.';
      await maya.setViewportSize({ width: 390, height: 844 });
      await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(reviewOf(held))}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const rejected = await decide(maya, 'reject', why);
      const failed = await settled(J, second);
      const page = await until(async () => {
        const p = await readRunPage(james, consoleUrl, second);
        return /failed/i.test(p.outcome ?? '') ? p : undefined;
      }, 30);
      // The reason is on the failed step: its row opens the step's attempts.
      await james.locator('[data-testid="run-step"][data-node-id="reply"]').click({ timeout: 10_000 }).catch(() => undefined);
      const text = (await james.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ');
      check('6 Maya, the reviewer, rejects at 390: the step takes its error port and the run page shows the reason', rejected.status === 200 && failed?.outcome === 'failed' && Boolean(page) && text.includes(why), { decided: rejected.status, outcome: failed?.outcome, tail: text.slice(-900) });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: 'services/agents-service/tests/fixtures/ai-steps-fake-openai', agentsEnv: { OPS_FLAGS: '["agents_v2"]' } },
);

finish();
