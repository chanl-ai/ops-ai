// uc-008 ui layer: docs/usecases/workflows/start-a-run-and-approve-its-wait/page.md, check 6. A builder starts a run of a
// published invoice approval workflow from its page in the console; the run page says it is waiting for a person; the
// approver finds the task in Human Tasks and approves it; the run page then says it succeeded with the outcome approved.
// Platform sign-in and a workflow worker on the scripted model; no model is called.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
const WF = `invoice_approval_${Math.random().toString(36).slice(2, 6)}`;
const node = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const DEFINITION = {
  schemaVersion: 2,
  id: WF,
  name: 'Invoice approval',
  nodes: [
    node('start', 'ops.trigger.request', 'Invoice received'),
    node('big', 'ops.flow.if', 'Over the limit', { conditions: [{ left: '$.input.amount', op: 'gt', right: 1000 }] }),
    node('review', 'ops.flow.humanReview', 'Finance manager decides', { title: 'Approve an invoice over the limit', summary: '$.input.invoiceId' }),
    node('approved', 'ops.flow.end', 'Approved', { outcome: 'approved' }),
    node('rejected', 'ops.flow.end', 'Rejected', { outcome: 'rejected' }),
    node('small', 'ops.flow.end', 'Under the limit', { outcome: 'auto_approved' }),
  ],
  connections: [link('start', 'payload', 'big'), link('big', 'true', 'review'), link('big', 'false', 'small'), link('review', 'approve', 'approved'), link('review', 'reject', 'rejected')],
};

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });

await withUiStack(
  async (consoleUrl, stack) => {
    const james = as(await tokenFor(JAMES));
    await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: james, body: JSON.stringify({ definition: DEFINITION }) });
    await fetch(`${agents}/v1/workflows/definitions/${WF}/publish-requests`, { method: 'POST', headers: james, body: JSON.stringify({ note: 'First release' }) });
    const worker = await stack.startWorker();
    const browser = await chromium.launch();
    const errors = [];
    try {
      const builder = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await builder.goto(`${consoleUrl}/workflows/definitions/${WF}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await builder.getByTestId('definition-start-run').click({ timeout: 120_000 });
      await builder.getByTestId('run-input-json-tab').click();
      await builder.getByTestId('definition-run-input').fill(JSON.stringify({ invoiceId: 'INV-2', amount: 1500 }));
      await builder.getByTestId('definition-start-run-submit').click();
      await builder.waitForURL(/\/build\/runs\/[^/?]+/, { timeout: 60_000 });
      const runId = decodeURIComponent(new URL(builder.url()).pathname.split('/').pop());
      await builder.getByTestId('run-waiting').waitFor({ timeout: 90_000 }).catch(() => undefined);
      const waitingText = (await builder.getByTestId('run-status').innerText().catch(() => '')).toLowerCase();

      // The approver finds the task in Human Tasks and approves it with a reason.
      const approver = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await approver.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(runId)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const question = (await approver.getByTestId('decision-question').innerText({ timeout: 60_000 }).catch(() => '')).trim();
      // The task offers its two options; the approver picks Approve and presses the one decide button.
      await approver.getByTestId('option-approve').click({ timeout: 60_000 });
      await approver.getByLabel('Reason').fill("Inside the quarter's budget.");
      await approver.getByTestId('decide').click();

      await builder.reload({ waitUntil: 'domcontentloaded' });
      const result = builder.getByTestId('run-result');
      const shown = await result.waitFor({ timeout: 90_000 }).then(() => true, () => false);
      const outcome = shown ? await result.getAttribute('data-outcome') : null;
      const status = (await builder.getByTestId('run-status').innerText().catch(() => '')).toLowerCase();
      check(
        '6 the run waits for a person, the approver approves the task in Human Tasks, and the run page says it succeeded as approved',
        /waiting/.test(waitingText) && question.length > 0 && outcome === 'approved' && /succeeded/.test(status) && errors.length === 0,
        { waitingText, question, outcome, status, errors },
      );
    } finally {
      await browser.close();
      await worker.stop();
    }
  },
  { platform: true },
);

finish();
