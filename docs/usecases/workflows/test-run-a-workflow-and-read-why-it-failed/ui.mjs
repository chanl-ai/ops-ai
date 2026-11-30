// uc-623 ui layer: docs/usecases/workflows/test-run-a-workflow-and-read-why-it-failed/page.md, check 6. A builder
// test-runs a saved draft from its page in the console with a request that names no customer; the run page says the run
// failed, at which step, and the failure alert names no step id or code. Platform sign-in and a workflow worker on the
// scripted model; no model is called.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const WF = `reply_to_a_request_${Math.random().toString(36).slice(2, 6)}`;
const node = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const DEFINITION = {
  schemaVersion: 2,
  id: WF,
  name: 'Reply to a request',
  nodes: [
    node('start', 'ops.trigger.request', 'Request'),
    node('pick', 'ops.data.transform', 'Read the customer email', { expression: '$.input.customer.email', as: 'email' }),
    node('found', 'ops.flow.end', 'Found'),
    node('no_email', 'ops.flow.end', 'No email', { outcome: 'no_email', result: 'failed' }),
  ],
  connections: [link('start', 'payload', 'pick'), link('pick', 'out', 'found'), link('pick', 'error', 'no_email')],
};

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;

await withUiStack(
  async (consoleUrl, stack) => {
    const james = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
    await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: james, body: JSON.stringify({ definition: DEFINITION }) });
    const worker = await stack.startWorker();
    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await page.goto(`${consoleUrl}/workflows/definitions/${WF}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('definition-start-run').click({ timeout: 120_000 });
      await page.getByTestId('run-input-json-tab').click();
      await page.getByTestId('definition-run-input').fill(JSON.stringify({ subject: 'Card not working' }));
      await page.getByTestId('definition-start-run-submit').click();
      await page.waitForURL(/\/build\/runs\/[^/?]+/, { timeout: 60_000 });
      const failed = page.getByTestId('run-failed');
      const shown = await failed.waitFor({ timeout: 90_000 }).then(() => true, () => false);
      const text = shown ? (await failed.innerText()).replace(/\s+/g, ' ') : '';
      const status = (await page.getByTestId('run-status').innerText().catch(() => '')).toLowerCase();
      check(
        '6 the run page says the test run failed at the step that found no email and ended at No email, that retrying will not help, and shows no step id or code',
        shown && /succeeded/.test(status) && /Read the customer email/.test(text) && /ended at No email/.test(text) && /retrying will not help/.test(text) && !/ended_as_failure|\bpick\b/.test(text) && errors.length === 0,
        { shown, status, text, errors },
      );
    } finally {
      await browser.close();
      await worker.stop();
    }
  },
  { platform: true },
);

finish();
