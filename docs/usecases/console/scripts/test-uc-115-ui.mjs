// uc-115 a run shows its workflow graph read-only with what passed, failed and was skipped, ui layer:
// docs/usecases/console/run-on-the-canvas.md. One workflow worker (the stack's locally, the deployed one on staging) runs
// three workflows this script saves, none of which calls a model: one whose steps all pass and whose other End is skipped,
// one whose formula step fails (a name has no balance) and ends at No summary, and one saved with no node positions,
// as an API caller or YAML import leaves it, to check the canvas lays it out as the editor does. Signed in on the login
// page as James (locally) or the builder role account (staging, with every name prefixed and cleaned up). Each step is
// checked on its own.
import { check, chromium, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';

const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });
const agents = T.agents;
const JAMES = T.email;
const PASSWORD = T.password;
const WORKFLOW = T.name('uc115_summary');
const FAIL_ID = T.name('uc115_fails');
const UNPLACED_ID = T.name('uc115_unplaced');

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

// No node carries a position: the server stores each at 0,0.
const UNPLACED = `
schemaVersion: 2
id: ${UNPLACED_ID}
name: ${T.name('Unplaced (uc-115)', 'label')}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request}
  - {id: fields, type: ops.data.set, typeVersion: 1, name: Set fields, parameters: {values: {customer: "$.input.customer"}}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: done}}
connections:
  - {from: {node: start, port: payload}, to: {node: fields, port: in}}
  - {from: {node: fields, port: out}, to: {node: done, port: in}}
`;

// Every step passes: a customer with a record reaches Summarised, and the End for a customer with none is skipped.
const SUMMARY = `
schemaVersion: 2
id: ${WORKFLOW}
name: ${T.name('Customer summary (uc-115)', 'label')}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request, position: {x: 0, y: 0}}
  - {id: summarise, type: ops.data.set, typeVersion: 1, name: Summarise the customer, position: {x: 384, y: 0}, parameters: {values: {customer: "$.input.customer"}}}
  - {id: known, type: ops.flow.if, typeVersion: 1, name: Nobody known, position: {x: 768, y: 0}, parameters: {conditions: [{left: "$.input.customer", op: eq, right: Nobody Known}]}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Summarised, position: {x: 1152, y: -100}, parameters: {outcome: summarised}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: No summary, position: {x: 1152, y: 100}, parameters: {outcome: no_summary, result: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: summarise, port: in}}
  - {from: {node: summarise, port: out}, to: {node: known, port: in}}
  - {from: {node: known, port: "false"}, to: {node: done, port: in}}
  - {from: {node: known, port: "true"}, to: {node: failed, port: in}}
`;

// The step reads a balance off a customer that is only a name, so its formula fails on its error port and the run ends at No summary.
const FAILS = `
schemaVersion: 2
id: ${FAIL_ID}
name: ${T.name('Summary with no record (uc-115)', 'label')}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request, position: {x: 0, y: 0}}
  - id: summarise
    type: ops.data.compute
    typeVersion: 1
    name: Summarise the customer
    position: {x: 384, y: 0}
    parameters: {values: {customer: "$.input.customer"}, expressions: {balance: "customer.balance"}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Summarised, position: {x: 768, y: -100}, parameters: {outcome: summarised}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: No summary, position: {x: 768, y: 100}, parameters: {outcome: no_summary, result: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: summarise, port: in}}
  - {from: {node: summarise, port: out}, to: {node: done, port: in}}
  - {from: {node: summarise, port: error}, to: {node: failed, port: in}}
`;

/** Saves a workflow from YAML and puts it live; James's publish of a new workflow needs no review. */
async function live(J, yaml, id) {
  const saved = await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ yaml }) });
  const out = await (await fetch(`${agents}/v1/workflows/definitions/${id}/publish-requests`, { method: 'POST', headers: J, body: '{}' })).json();
  if (!saved.ok || out.data?.status !== 'approved') throw new Error(`setup: ${id} saved ${saved.status} ${(await saved.clone().text()).slice(0, 300)}; published ${JSON.stringify(out).slice(0, 200)}`);
}

/** Starts a live run and waits until the worker has finished it. */
async function runFor(J, customer, workflowId = WORKFLOW) {
  const started = await (await fetch(`${agents}/v1/runs`, { method: 'POST', headers: J, body: JSON.stringify({ workflowId, input: { customer } }) })).json();
  if (!started.data) throw new Error(`start: ${JSON.stringify(started).slice(0, 300)}`);
  for (let i = 0; i < 120; i++) {
    const run = (await (await fetch(`${agents}/v1/runs/${started.data.runId}`, { headers: J })).json()).data;
    if (['succeeded', 'failed', 'cancelled'].includes(run?.status)) return run;
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`run ${started.data.runId} did not finish`);
}

try {
await withUiStack(
  async (consoleUrl, stack) => {
    await stack.startWorker();
    const J = await T.headers();
    await live(J, SUMMARY, WORKFLOW);
    const good = await runFor(J, 'Priya Natarajan');
    await live(J, FAILS, FAIL_ID);
    const bad = await runFor(J, 'Nobody Known', FAIL_ID);
    await live(J, UNPLACED, UNPLACED_ID);
    const plain = await runFor(J, 'Priya Natarajan', UNPLACED_ID);
    console.log('runs', JSON.stringify({ good: [good.status, good.steps.map((s) => `${s.nodeId}:${s.status}:${s.port}`)], bad: [bad.status, bad.steps.map((s) => `${s.nodeId}:${s.status}:${s.port}`)] }));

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
      const marks = async (runId) => {
        await page.goto(`${consoleUrl}/workflows/runs/${runId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('run-canvas').locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
        return Object.fromEntries(await page.getByTestId('run-canvas').locator('[data-testid="definition-node"]').evaluateAll((els) => els.map((e) => [e.getAttribute('data-node-id'), e.getAttribute('data-run')])));
      };

      // 1. A run that succeeded: the steps it ran pass, the End it did not reach is skipped.
      await step('1 a succeeded run marks its steps passed and the other End skipped', async () => {
        const m = await marks(good.id);
        check('1 a succeeded run marks its steps passed and the other End skipped', m.start === 'passed' && m.summarise === 'passed' && m.done === 'passed' && m.failed === 'skipped', m);
      });

      // 2. A run whose formula step failed: that step is marked failed, the error path's End passed, Summarised skipped.
      await step('2 a failed step is marked failed and the path not taken skipped', async () => {
        const m = await marks(bad.id);
        check('2 a failed step is marked failed and the path not taken skipped', m.start === 'passed' && m.summarise === 'failed' && m.failed === 'passed' && m.done === 'skipped', m);
      });

      // 3. Clicking the failed step opens its input, output and error.
      await step('3 the failed step opens with its input and error', async () => {
        await page.getByTestId('run-canvas').locator('[data-node-id="summarise"]').click();
        const sheet = page.getByRole('dialog');
        await sheet.waitFor({ timeout: 30_000 });
        const text = await sheet.innerText();
        // The output sits below the input; the sheet scrolls, and innerText reads all of it.
        const failedStep = bad.steps.find((s) => s.nodeId === 'summarise');
        // What the step answered on its error port: its error text when it has one, else its output.
        const why = failedStep?.error ?? failedStep?.output?.error ?? '';
        check(
          '3 the failed step opens with its input and error',
          failedStep?.status === 'error' && text.includes('Nobody Known') && /Error/.test(text) && !!why && text.includes(why.slice(0, 40)),
          { text: text.slice(0, 600), why },
        );
      });

      // 4. A workflow saved with no positions is laid out, not drawn with every node on one spot.
      await step('4 an unplaced workflow is laid out with no two nodes on one spot', async () => {
        const m = await marks(plain.id);
        const boxes = await page.getByTestId('run-canvas').locator('[data-testid="definition-node"]').evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return `${Math.round(r.x)},${Math.round(r.y)}`; }));
        check('4 an unplaced workflow is laid out with no two nodes on one spot', boxes.length === 3 && new Set(boxes).size === 3 && m.done === 'passed', { boxes, m });
      });

      // 5. The Graph section says when the workflow cannot be read, and offers a retry, instead of leaving a gap.
      const errorsBefore = errors.length;
      await step('5 the Graph section shows an error with a retry when the workflow does not load', async () => {
        await page.route('**/v1/workflows/definitions/**', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{"success":false,"error":{"code":"internal","message":"boom","status":500}}' }));
        await page.goto(`${consoleUrl}/workflows/runs/${plain.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const shown = await page.getByTestId('run-graph-error').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const retry = shown && (await page.getByTestId('run-graph-error').getByRole('button').count()) > 0;
        await page.unroute('**/v1/workflows/definitions/**');
        check('5 the Graph section shows an error with a retry when the workflow does not load', shown && retry);
        // Page errors from the refused request are this step's own; earlier ones stay counted.
        errors.splice(errorsBefore);
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { demo: true },
);
} finally {
  // Runs whether the checks passed or not: deletes the prefix's workflows, or archives one that has run.
  T.cleanUp();
}

finish();
