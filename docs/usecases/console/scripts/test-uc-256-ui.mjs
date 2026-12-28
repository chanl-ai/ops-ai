// uc-256 A case page says what it is about, what it waits on and what is next, ui layer:
// docs/usecases/console/case-page-assembled.md. Platform sign-in as Priya (admin of Operations); a workflow
// configured here opens a seeded `complaint` case and waits on a person, so nothing in the console knows the use case.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, FILES_PORT, PLATFORM_PORT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { decideOpenTask } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
// Priya runs Operations, so she can decide its Human Tasks; James, a Builder, builds and starts the workflow.
const PRIYA = 'p.shah@harborpine.example';
// Nadia is in another team, so the case is not hers to open.
const NADIA = 'n.petrov@harborpine.example';
const SHOTS = evidenceDir('256', 'screens');
const DEFINITION = `
schemaVersion: 2
id: uc256_fee_dispute
name: Fee dispute (uc-256)
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Dispute}
  - id: open
    type: ops.action.openCase
    typeVersion: 1
    name: Open a case
    parameters:
      subject: "Fee dispute from {$.input.customerName}"
      priority: high
      customerId: "$.input.customerId"
      customerName: "$.input.customerName"
      caseType: complaint
      fields: {amount: "$.input.amount", complaint: "$.input.complaint", category: fees}
  - id: review
    type: ops.flow.humanReview
    typeVersion: 1
    name: Approve waiving the fee
    parameters: {title: "Waive {$.input.amount} for {$.input.customerName}", approves: waive}
  - id: waive
    type: ops.action.tool
    typeVersion: 1
    name: Waive the fee
    parameters:
      operation: waive_fee
      approvedBy: review
      input: {cardAccount: "$.input.cardAccount", feeId: "$.input.feeId", amount: "$.input.amount"}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Waived, parameters: {outcome: waived}}
  - {id: declined, type: ops.flow.end, typeVersion: 1, name: Declined, parameters: {outcome: declined}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: Could not finish, parameters: {outcome: failed, result: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: open, port: in}}
  - {from: {node: open, port: opened}, to: {node: review, port: in}}
  - {from: {node: open, port: error}, to: {node: failed, port: in}}
  - {from: {node: review, port: approve}, to: {node: waive, port: in}}
  - {from: {node: review, port: reject}, to: {node: declined, port: in}}
  - {from: {node: waive, port: ok}, to: {node: done, port: in}}
  - {from: {node: waive, port: refused}, to: {node: failed, port: in}}
  - {from: {node: waive, port: error}, to: {node: failed, port: in}}
`;
/** The same kind of case opened by an email, so a case has an email to list. */
const EMAIL_DEFINITION = `
schemaVersion: 2
id: uc256_fee_email
name: Fee dispute by email (uc-256)
nodes:
  - {id: start, type: ops.trigger.email, typeVersion: 1, name: Email received, parameters: {mailbox: disputes@harborpine.example, folder: inbox}}
  - id: open
    type: ops.action.openCase
    typeVersion: 1
    name: Open a case
    parameters: {subject: "$.input.subject", priority: normal, customerId: "$.input.from", customerName: "$.input.from"}
  - {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Read the dispute, parameters: {title: "Read {$.input.subject}"}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Read, parameters: {outcome: read}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: Could not finish, parameters: {outcome: failed, result: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: open, port: in}}
  - {from: {node: open, port: opened}, to: {node: review, port: in}}
  - {from: {node: open, port: error}, to: {node: failed, port: in}}
  - {from: {node: review, port: approve}, to: {node: done, port: in}}
  - {from: {node: review, port: reject}, to: {node: done, port: in}}
`;
const DISPUTE = { customerId: 'CUS-118842', customerName: 'Marcus Bell', cardAccount: 'CARD-4471', feeId: 'FEE-3901', amount: 35, complaint: 'Charged a late fee after paying on time' };
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const data = async (r) => (await r.json().catch(() => ({}))).data;

async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
  }
}

await withUiStack(
  async (consoleUrl, stack) => {
    const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
    const J_POST = async (path, body) => fetch(`${agents}/v1${path}`, { method: 'POST', headers: J, body: JSON.stringify(body) });
    const saved = [];
    for (const yaml of [DEFINITION, EMAIL_DEFINITION]) saved.push((await J_POST('/workflows/definitions', { yaml })).status);
    const live = await data(await J_POST('/workflows/definitions/uc256_fee_dispute/publish-requests', {}));
    await stack.startWorker();
    /** The case a started run opened, once the run waits on a person. */
    const opened = async (response) => {
      const runId = (await data(response))?.runId;
      for (let i = 0; i < 90 && runId; i++) {
        const run = (await data(await fetch(`${agents}/v1/runs/${runId}`, { headers: J }))) ?? {};
        const caseId = run.status === 'waiting' && (run.steps ?? []).find((s) => s.nodeId === 'open')?.output?.caseId;
        if (caseId) return { runId, caseId };
        await new Promise((r) => setTimeout(r, 1000));
      }
      return { runId };
    };
    const dispute = async (input) => opened(await J_POST('/runs', { workflowId: 'uc256_fee_dispute', input, runKey: `uc256-${input.customerId}-${Date.now()}` }));
    // A test email from the start form: it is recorded and starts its run as one read from a mailbox does,
    // and needs no mailbox connected.
    const email = async (from, subject) => opened(await J_POST('/runs/start', { workflowId: 'uc256_fee_email', mode: 'test', values: { from, subject, body: 'Please return the fee.' } }));
    // Two customers for each kind of case: the other one's rows are there to be left out of a list of this case alone.
    const [{ runId, caseId }, other, mailed, otherMailed] = await Promise.all([
      dispute(DISPUTE),
      dispute({ ...DISPUTE, customerId: 'CUS-204417', customerName: 'Ana Ruiz' }),
      email('marcus.bell@mail.example', 'Late fee on my card'),
      email('ana+fees@mail.example', 'Fee charged twice'),
    ]);
    const cases = [{ runId, caseId }, other, mailed, otherMailed];
    check('1 the workflow goes live, and each run and test email waits with a case open', saved.every((x) => x === 201) && live?.status === 'approved' && cases.every((c) => !!c.caseId), { saved, live: live?.status, cases });
    if (!cases.every((c) => c.caseId)) return;

    mkdirSync(SHOTS, { recursive: true });
    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
      page.setDefaultTimeout(60_000);
      page.on('pageerror', (e) => errors.push(e.message));
      const read = [];
      page.on('request', (r) => {
        const u = new URL(r.url());
        // The sidebar's open-task count (one row) is the shell's, not the page's.
        if (u.port === String(AGENTS_PORT) && u.searchParams.get('pageSize') !== '1') read.push(`${r.method()} ${u.pathname}`);
      });
      const signIn = async (on, person) => {
        await on.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await on.getByLabel('Email').fill(person);
        await on.getByLabel('Password').fill('northfield-demo');
        await on.getByRole('button', { name: /^Sign in/ }).first().click();
        await on.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      };
      await signIn(page, PRIYA);

      const openCase = async (id = caseId) => {
        read.length = 0;
        // The page first draws the copy this browser saved, so the server's own answer is waited for too.
        const answered = page.waitForResponse((r) => new URL(r.url()).pathname === `/v1/cases/${id}` && r.request().method() === 'GET' && r.ok(), { timeout: 120_000 });
        await page.goto(`${consoleUrl}/cases/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await answered;
        await page.getByTestId('case-details-card').waitFor();
        await page.waitForLoadState('networkidle');
      };
      /** Does `act`, waits for the answer of the list it asks for, and reads the rows the page then shows. */
      const rowsAfter = async (act) => {
        const answer = page.waitForResponse((r) => new URL(r.url()).pathname === '/v1/activity' && new URL(r.url()).searchParams.get('pageSize') !== '1' && r.ok(), { timeout: 60_000 });
        await act();
        await answer;
        await page.getByTestId('table-pager').waitFor();
        await page.waitForLoadState('networkidle');
        return page.locator('[data-testid^="activity-row-"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-testid').slice('activity-row-'.length)));
      };
      const [allRuns, allEmails] = ['All runs', 'All emails'].map((name) => page.getByRole('link', { name }));
      const recorded = async (query) => (await data(await fetch(`${agents}/v1/activity?${query}&page=1&pageSize=25`, { headers: J }))).data.map((r) => r.id);
      /** Opens a case, follows one of its links to Activity, and reads what the page lists and says it lists. */
      const listOf = async (id, link) => {
        await openCase(id);
        const shown = await rowsAfter(() => link.click());
        const said = (await page.getByTestId('activity-source').innerText({ timeout: 5_000 }).catch(() => 'nothing')).replace(/\s+/g, ' ').trim();
        return { shown, said };
      };
      await openCase();

      await step('2 the header, what is left and the fields come from one case request', async () => {
        const text = async (id) => (await page.getByTestId(id).innerText()).replace(/\s+/g, ' ').trim();
        const title = await text('page-title');
        const badges = [await text('case-status-badge'), await text('case-priority-badge'), await text('case-timer')];
        const left = await text('case-whats-left');
        const rows = await page.locator('[data-testid^="case-field-"]').evaluateAll((els) => els.map((e) => [e.getAttribute('data-testid').slice(11), e.innerText.replace(/\s+/g, ' ').trim()]));
        const caseReads = read.filter((x) => x.startsWith('GET ') && x.includes(`/v1/cases/${caseId}`));
        const joins = read.filter((x) => /^GET .*\/(reviews|runs|files)(\?|$)/.test(x));
        check(
          '2 the header, what is left and the fields come from one case request',
          title === 'Fee dispute from Marcus Bell' && badges[0] === 'Open' && badges[1] === 'High' && /^Resolution .*left$/.test(badges[2]) && /^What's left: waiting on Operations /.test(left) &&
            rows.map(([k]) => k).join(',') === 'complaint,category,urgency,amount' && /35\.00/.test(rows.find(([k]) => k === 'amount')?.[1] ?? '') &&
            caseReads.length >= 1 && caseReads.every((x) => x === `GET /v1/cases/${caseId}`) && joins.length === 0,
          { title, badges, left, rows, caseReads, joins },
        );
      });

      await step('3 it lists the waiting task and the drafted action, each linking to the task', async () => {
        const task = page.getByTestId('case-whats-left').getByRole('link');
        const action = page.getByTestId('case-action-pending');
        const taskText = (await task.allInnerTexts()).join(' | ').replace(/\s+/g, ' ');
        const hrefs = [await task.first().getAttribute('href'), await action.getByRole('link').first().getAttribute('href')];
        const actionText = (await action.innerText()).replace(/\s+/g, ' ');
        check(
          '3 it lists the waiting task and the drafted action, each linking to the task',
          (await task.count()) === 1 && /Waive fee/.test(taskText) && /35/.test(taskText) && hrefs.every((h) => decodeURIComponent(h ?? '').startsWith(`/reviews/${runId}:review`)) && (await action.count()) === 1 && /Waiting on its task/.test(actionText),
          { taskText, hrefs, actionText },
        );
      });

      await page.screenshot({ path: join(SHOTS, 'case-page-1280.png'), fullPage: true });

      await step('4 the rail links the run and workflow, and the activity reads in sentences', async () => {
        const run = await page.getByTestId('case-link-run').getAttribute('href').catch(() => null) ?? (await page.getByTestId('case-link-run').getByRole('link').first().getAttribute('href'));
        const details = (await page.getByTestId('case-details-card').innerText()).replace(/\s+/g, ' ');
        const lines = await page.getByTestId('case-feed-line').allInnerTexts();
        check(
          '4 the rail links the run and workflow, and the activity reads in sentences',
          run?.endsWith(runId) && /Fee dispute \(uc-256\)/.test(details) && lines.length === 3 && !lines.some((l) => /wfrun_|run:/.test(l)),
          { run, details: details.slice(0, 200), lines },
        );
      });

      await step('5 All runs lists the runs of the case it was followed from, and names it', async () => {
        const got = [await listOf(caseId, allRuns), await listOf(other.caseId, allRuns)];
        await page.screenshot({ path: join(SHOTS, 'case-all-runs-1280.png'), fullPage: true });
        const wanted = [`workflow_run:${runId}`, `workflow_run:${other.runId}`];
        const every = await recorded('kind=workflow_run');
        check(
          '5 All runs lists the runs of the case it was followed from, and names it',
          got.every((g, i) => g.shown.join() === wanted[i]) && /Fee dispute from Marcus Bell/.test(got[0].said) && /Fee dispute from Ana Ruiz/.test(got[1].said) && every.length === 4,
          { got, wanted, every },
        );
      });

      await step('6 All emails, and an email named on the case, list the emails of that case alone', async () => {
        const got = [await listOf(mailed.caseId, allEmails), await listOf(otherMailed.caseId, allEmails), await listOf(mailed.caseId, page.getByTestId('case-link-email').getByRole('link'))];
        const wanted = [await recorded(`case=${mailed.caseId}&kind=email`), await recorded(`case=${otherMailed.caseId}&kind=email`)];
        wanted.push(wanted[0]);
        const every = await recorded('kind=email');
        check(
          '6 All emails, and an email named on the case, list the emails of that case alone',
          got.every((g, i) => g.shown.length === 1 && g.shown.join() === wanted[i].join()) && wanted[0][0] !== wanted[1][0] && /Late fee on my card/.test(got[0].said) && /Fee charged twice/.test(got[1].said) && every.length === 2,
          { got, wanted, every },
        );
      });

      await step('7 the case stays when the kind and status change, and Show all lists everything', async () => {
        const one = await recorded(`case=${mailed.caseId}`);
        const kept = await rowsAfter(() => page.getByTestId('reset-all-filters').click());
        const saidKept = await page.getByTestId('activity-source').innerText();
        // Show all is pressed with filters still chosen, once from a case and once from a workflow's own link.
        const showAll = async () => ({
          rows: await rowsAfter(() => page.getByTestId('activity-source').getByRole('link', { name: 'Show all' }).click()),
          line: await page.getByTestId('activity-source').count(),
          filtered: await page.getByTestId('reset-all-filters').count(),
        });
        await page.getByRole('button', { name: /^Status/ }).first().click();
        await page.getByTestId('facet-option-waiting').click();
        const waiting = await rowsAfter(() => page.getByTestId('facet-apply').click());
        const waitingHere = await recorded(`case=${mailed.caseId}&status=waiting`);
        const fromCase = await showAll();
        const ofWorkflow = await rowsAfter(() => page.goto(`${consoleUrl}/activity?source=workflow:uc256_fee_dispute&name=Fee%20dispute&kind=workflow_run&status=waiting`, { waitUntil: 'domcontentloaded', timeout: 120_000 }));
        const fromWorkflow = await showAll();
        const everything = (await recorded('')).slice(0, 10);
        check(
          '7 the case stays when the kind and status change, and Show all lists everything',
          kept.join() === one.join() && one.length > 1 && /Late fee on my card/.test(saidKept) && waiting.length === 1 && waiting.join() === waitingHere.join() && ofWorkflow.length === 2 &&
            [fromCase, fromWorkflow].every((x) => x.rows.join() === everything.join() && x.line === 0 && x.filtered === 0),
          { kept, one, saidKept, waiting, waitingHere, fromCase, ofWorkflow, fromWorkflow, everything },
        );
      });

      await step('8 approved where its link opens it, the case shows the action approved and nothing left', async () => {
        await openCase();
        // The link opens the task in Human Tasks, where it is decided.
        await page.getByTestId('case-whats-left').getByRole('link').first().click();
        await page.waitForURL(/\/(reviews|work\/tasks)/);
        const decided = await decideOpenTask(page);
        await page.screenshot({ path: join(SHOTS, 'case-task-decided-1280.png') });
        let left = '';
        for (let i = 0; i < 30 && !/Nothing is left/.test(left); i++) {
          await openCase();
          left = (await page.getByTestId('case-whats-left').innerText()).replace(/\s+/g, ' ');
        }
        const [approved, pending, tasks] = [await page.getByTestId('case-action-approved').count(), await page.getByTestId('case-action-pending').count(), await page.getByTestId('case-whats-left').getByRole('link').count()];
        check('8 approved where its link opens it, the case shows the action approved and nothing left', decided === 200 && /^Nothing is left on this case/.test(left) && approved === 1 && pending === 0 && tasks === 0, { decided, left, approved, pending, tasks });
      });

      await step('9 a person of another team gets the answer the API gives, and no name', async () => {
        const hers = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
        await signIn(hers, NADIA);
        const refused = hers.waitForResponse((r) => new URL(r.url()).pathname === '/v1/activity' && new URL(r.url()).searchParams.get('case') === caseId, { timeout: 60_000 });
        await hers.goto(`${consoleUrl}/activity?case=${caseId}&kind=workflow_run`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const status = (await refused).status();
        await hers.getByRole('link', { name: 'Show all activity' }).waitFor();
        const text = (await hers.locator('main').first().innerText()).replace(/\s+/g, ' ');
        const rows = await hers.locator('[data-testid^="activity-row-"]').count();
        await hers.screenshot({ path: join(SHOTS, 'case-of-another-team-1280.png') });
        check('9 a person of another team gets the answer the API gives, and no name', status === 404 && rows === 0 && !/Marcus Bell|Fee dispute/.test(text), { status, rows, text: text.slice(0, 300) });
      });

      await step("10 the customer's name and All cases for this customer list that customer's cases, a closed one too", async () => {
        const closed = await fetch(`${agents}/v1/cases/${other.caseId}`, { method: 'PATCH', headers: { ...J, Authorization: `Bearer ${await tokenFor(PRIYA)}` }, body: JSON.stringify({ status: 'closed' }) });
        const listed = () => page.locator('tbody tr').filter({ hasText: 'case_' }).evaluateAll((els) => els.map((e) => e.innerText.match(/case_\w+/)[0]));
        const casesOf = async (id, link) => {
          await openCase(id);
          await link.click();
          await page.getByTestId('table-pager').waitFor();
          await page.waitForLoadState('networkidle');
          return { cases: await listed(), chip: (await page.getByRole('link', { name: /^Customer / }).innerText()).replace(/\s+/g, ' ').trim() };
        };
        const all = page.getByRole('link', { name: 'All cases for this customer' });
        const got = [await casesOf(other.caseId, all), await casesOf(caseId, page.getByTestId('case-details-card').getByRole('link', { name: 'Marcus Bell' })), await casesOf(otherMailed.caseId, all)];
        const wanted = [other, { caseId }, otherMailed].map((c) => c.caseId);
        const names = ['Customer Ana Ruiz', 'Customer Marcus Bell', 'Customer ana+fees@mail.example'];
        await page.getByTestId('reset-all-filters').click();
        await page.waitForURL((u) => u.search === '');
        await page.getByTestId('table-pager').waitFor();
        await page.waitForLoadState('networkidle');
        const [open, chips] = [await listed(), await page.getByRole('link', { name: /^Customer / }).count()];
        check(
          "10 the customer's name and All cases for this customer list that customer's cases, a closed one too",
          closed.ok && got.every((g, i) => g.cases.join() === wanted[i] && g.chip === names[i]) && open.length === 3 && chips === 0,
          { closed: closed.status, got, wanted, open, chips },
        );
      });

      await step('11 opened at 400px nothing scrolls sideways', async () => {
        await page.setViewportSize({ width: 400, height: 900 });
        await openCase();
        await page.getByTestId('case-whats-left').waitFor();
        await page.screenshot({ path: join(SHOTS, 'case-page-400.png'), fullPage: true });
        const sideways = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        check('11 opened at 400px nothing scrolls sideways', sideways <= 0, { sideways });
      });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  // The demo stack: its tool gateway holds the waive tool, without which the workflow may not go live. An email's text is kept in
  // Files.
  { platform: true, demo: true, agentsEnv: { OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}` } },
);
finish();
