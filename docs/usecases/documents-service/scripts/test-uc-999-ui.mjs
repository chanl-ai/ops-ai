// uc-999 A read the model could not finish goes to a person who must fill the required fields, ui layer:
// docs/usecases/documents-service/a-read-the-model-could-not.md. The demo stack with platform sign-in, a worker and a
// fake model whose answer to the restraining notice TEST001.pdf is cut off on every ask, so the read is asked twice and
// then waits for a person. James publishes a court orders workflow and starts it on the notice; Maya opens its Check
// the read task in Human Tasks, sees why nothing was read and which fields are required, cannot approve until both are
// typed, then types them and approves, and the workflow's next step receives what she typed.
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { FILES_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

import { JAMES, MAYA, PASSWORD, agents, as, decideOpenTask, saveAndPublish, settled } from '../../lib/workflow_ui.mjs';

const files = `http://127.0.0.1:${FILES_PORT}`;
const FIXTURES = join(ROOT, 'services/documents-service/tests/fixtures');
const NOTICE = join(FIXTURES, 'restraining/TEST001.pdf');
// The fake model's rule for the notice's field read, whose case number SYN-2026-0001 is printed on the page.
const NOTICE_RULE = '^Fields:.*SYN\\-2026\\-0001';
// What the restraining notice type requires of a person, by field key and by the label the console shows.
const REQUIRED = { case_no: 'Case number', debtor_name: 'Debtor' };
const CASE = 'RN-2041';
const DEBTOR = 'Priya Natarajan';
const RUN = Math.random().toString(16).slice(2, 8);
const SHOTS = evidenceDir('999', 'screens');
const data = async (r) => {
  const body = await r.json().catch(() => ({}));
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};

/** The shared fake-model rules with the notice's reply ended early on every ask, the second ask included. */
function cutOffRules() {
  const rules = JSON.parse(readFileSync(join(FIXTURES, 'fake-model/script.json'), 'utf8'));
  const ended = rules.rules.filter((r) => r.when === NOTICE_RULE);
  if (!ended.length) throw new Error('setup: no fake-model rule answers the notice');
  for (const rule of ended) rule.ends = 'cut_off';
  const dir = evidenceDir('999', 'fake-model');
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'script.json'), JSON.stringify(rules));
  return dir;
}

/** A person's upload, as the Files page makes it: a ticket, the bytes, then complete. */
async function upload(headers, name, body) {
  const ticket = await data(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers, body: JSON.stringify({ name, size: body.length, mime: 'application/pdf', purpose: 'case_attachment' }) }));
  const put = await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...headers, ...ticket.headers }, body });
  if (put.status !== 204) throw new Error(`setup: the upload of ${name} answered ${put.status}`);
  return (await data(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers }))).file;
}

/** Starts the workflow from the start form its Request trigger declares, as Run does in the editor; returns the run id. */
async function startOnFile(headers, workflowId, fileId) {
  const r = await fetch(`${agents}/v1/runs/start`, { method: 'POST', headers, body: JSON.stringify({ workflowId, values: { fileId } }) });
  const body = await r.json().catch(() => ({}));
  const id = body.data?.runId ?? body.data?.id;
  if (!id) throw new Error(`starting ${workflowId}: ${r.status} ${JSON.stringify(body).slice(0, 300)}`);
  return id;
}

const end = (id, outcome, output) => ({ id, type: 'ops.flow.end', typeVersion: 1, name: outcome, parameters: { outcome, ...(output ? { output } : {}) } });
const wire = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });

/** A builder's workflow: the notice read with the restraining notice type, a person's check of the read, and an end that carries what the person typed. */
function courtOrders(id) {
  const fileInput = { type: 'object', required: ['fileId'], properties: { fileId: { type: 'string', format: 'file' } } };
  return {
    schemaVersion: 2,
    id,
    name: `Court orders ${RUN}`,
    nodes: [
      { id: 'start', type: 'ops.trigger.request', typeVersion: 1, parameters: { inputSchema: fileInput } },
      { id: 'read', type: 'ops.ai.extract', typeVersion: 1, name: 'Read the notice', parameters: { file: '$.input.fileId', documentType: { id: 'restraining_notice', version: 1 } } },
      { id: 'check', type: 'ops.flow.humanReview', typeVersion: 1, name: 'Check the read', parameters: { title: 'Type what was not read', summary: { document: 'TEST001.pdf', read: '$.nodes.read.out' }, editable: '$.nodes.read.out.fields' } },
      end('whole', 'read_whole'),
      end('unreadable', 'unreadable'),
      end('failed', 'failed'),
      end('rejected', 'rejected'),
      end('typed', 'typed', '$.nodes.check.out.edited'),
    ],
    connections: [wire('start', 'payload', 'read'), wire('read', 'ok', 'whole'), wire('read', 'review', 'check'), wire('read', 'unreadable', 'unreadable'), wire('read', 'error', 'failed'), wire('check', 'approve', 'typed'), wire('check', 'reject', 'rejected')],
  };
}

// The page a failed step leaves on screen is kept beside the run's other shots.
let current;
async function step(name, body) {
  try {
    await body();
  } catch (e) {
    if (current) await current.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => undefined);
    check(name, false, String(e).slice(0, 400));
  }
}

async function shots(page, name) {
  mkdirSync(SHOTS, { recursive: true });
  for (const [width, height] of [[1440, 1000], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(400);
    await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
}

await withUiStack(
  async (consoleUrl, stack) => {
    // The worker runs the workflow's read step: without one the run never leaves its first step.
    await stack.startWorker();
    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await as(JAMES);
      const wid = `uc999_court_orders_${RUN}`;
      const published = await saveAndPublish(james, courtOrders(wid));
      // Its own bytes (a comment after %%EOF, which readers ignore): files-service keeps one file per digest.
      const notice = await upload(james, `TEST001-${RUN}.pdf`, Buffer.concat([readFileSync(NOTICE), Buffer.from(`\n% uc-999 ${RUN}\n`)]));
      const runId = await startOnFile(james, wid, notice.id);
      const waiting = await settled(james, runId, { orWaiting: true, seconds: 180 });
      const ready = published.live && waiting?.status === 'waiting' && waiting.waiting?.node === 'check';
      check('1 setup: the workflow is live and the cut-off notice stops at Check the read', ready, { live: published.live, saved: published.saved?.status, status: waiting?.status, at: waiting?.waiting?.node, outcome: waiting?.outcome, error: waiting?.error });
      if (!ready) throw new Error('setup: the read never waited for a person, so the console has nothing to open');
      const task = `${runId}:${waiting.waiting.node}:${waiting.waiting.iteration ?? 1}`;

      const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      current = page;
      await page.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(task)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('document-read').waitFor({ timeout: 120_000 });
      const approve = () => page.getByTestId('option-approve');
      const held = () => page.getByTestId('decide');
      const why = () => page.getByTestId('decide-why');
      const heldText = async (hasText) => {
        await why().filter({ hasText }).waitFor({ timeout: 15_000 });
        return (await why().innerText()).replace(/\s+/g, ' ');
      };

      await step('2 the task says the model did not finish reading even after trying again, marks the case number and debtor Required, and offers an empty box for each', async () => {
        const reason = (await page.getByTestId('read-reason').innerText()).replace(/\s+/g, ' ');
        const marked = await page.locator('[data-testid^="read-required-0-"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-testid').replace('read-required-0-', '')).sort());
        const boxes = await Promise.all(Object.keys(REQUIRED).map((key) => page.getByTestId(`read-input-0-${key}`).inputValue()));
        check(
          '2 the task says the model did not finish reading even after trying again, marks the case number and debtor Required, and offers an empty box for each',
          /did not finish reading this file, even after trying again/.test(reason) && marked.join() === Object.keys(REQUIRED).sort().join() && boxes.every((v) => v === ''),
          { reason, marked, boxes },
        );
      });

      await step('3 Approve is held back naming both required fields, and one typed leaves it held naming the other', async () => {
        await approve().click();
        const both = await heldText(/Fill 2 required fields first/);
        const stoppedBoth = await held().isDisabled();
        await shots(page, 'held');
        await page.getByTestId('read-input-0-case_no').fill(CASE);
        const rest = await heldText(/Fill 1 required field first/);
        const stoppedRest = await held().isDisabled();
        check(
          '3 Approve is held back naming both required fields, and one typed leaves it held naming the other',
          Object.values(REQUIRED).every((label) => both.includes(label)) && stoppedBoth && rest.includes(REQUIRED.debtor_name) && !rest.includes(REQUIRED.case_no) && stoppedRest,
          { both, stoppedBoth, rest, stoppedRest },
        );
      });

      let status = 0;
      let sent;
      await step('4 with both typed Approve is accepted, and the decision sends what was typed', async () => {
        await page.getByTestId('read-input-0-debtor_name').fill(DEBTOR);
        await page.waitForFunction(() => document.querySelector('[data-testid="decide"]')?.disabled === false, undefined, { timeout: 15_000 });
        const request = page.waitForRequest((r) => r.method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
        // The shared helper presses Decide and confirms with the password when the team asks for it.
        status = await decideOpenTask(page);
        sent = (await request)?.postDataJSON();
        check(
          '4 with both typed Approve is accepted, and the decision sends what was typed',
          status === 200 && sent?.inputs?.edited?.[0]?.values?.case_no === CASE && sent.inputs.edited[0].values.debtor_name === DEBTOR,
          { status, sent: sent?.inputs },
        );
      });

      await step('5 the workflow ends typed, and its next step received the case number and debtor she typed', async () => {
        const done = await settled(james, runId, { seconds: 120 });
        const received = JSON.stringify(done?.output ?? null);
        check(
          '5 the workflow ends typed, and its next step received the case number and debtor she typed',
          done?.status === 'succeeded' && done.outcome === 'typed' && received.includes(CASE) && received.includes(DEBTOR),
          { decision: status, status: done?.status, outcome: done?.outcome, error: done?.error, output: received.slice(0, 300) },
        );
      });
      check('6 no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: cutOffRules() },
);
finish();
