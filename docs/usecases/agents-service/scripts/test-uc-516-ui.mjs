// uc-516 An account admin sees every background process and what it did, ui layer:
// docs/usecases/agents-service/an-account-admin-sees-every-background-process.md. The run's own demo stack;
// platform sign-in as Wanjiru (an Admin in every team), James (a builder of Operations) and Nadia (Security).
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, FILES_PORT, PLATFORM_PORT, ROOT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const WANJIRU = 'w.kamau@harborpine.example';
const JAMES = 'j.richardson@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
// Read from the product: every process it lists (one behind an install switch may be absent), and the seconds since its
// last run from which the workflow worker reads late, and then stopped.
const [LISTED, LATE_AFTER_S, STOPPED_AFTER_S] = JSON.parse(
  execFileSync(
    'uv',
    [
      'run',
      '--quiet',
      'python',
      '-c',
      'import json; from ops_store import background as b; print(json.dumps([[p.key for p in b.PROCESSES if p.only_if is None], b.LATE_AFTER * b.WRITE_EVERY_S, b.STOPPED_AFTER * b.WRITE_EVERY_S]))',
    ],
    { cwd: join(ROOT, 'services/agents-service'), encoding: 'utf8' },
  ),
);
// What a deleted file starts, named as its workflow is.
const PURGE = `Ran ${JSON.parse(readFileSync(join(ROOT, 'services/agents-service/seed/event_workflows.json'), 'utf8')).find((w) => w.id === 'file_deleted_purge').name}`;
const SHOTS = evidenceDir('516', 'screens');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const data = async (r) => {
  const body = await r.json().catch(() => ({}));
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};
/** The titles a person's Activity lists under background jobs, once the page has drawn the server's own answer. */
async function backgroundJobsOf(page, consoleUrl) {
  const answered = page.waitForResponse((r) => /\/v1\/activity\?/.test(r.url()) && r.url().includes('kind=background') && r.ok(), { timeout: 120_000 });
  await page.goto(`${consoleUrl}/activity?kind=background`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const ids = (await (await answered).json()).data.data.map((r) => r.id);
  for (const id of ids) await page.getByTestId(`activity-row-${id}`).waitFor();
  if (!ids.length) await page.getByText(/^No activity/).first().waitFor();
  return page.locator('[data-testid^="activity-row-"]').allInnerTexts();
}
/** The worker's state with its age by its own last run, at least and at most, since the answer is given in between. */
const workerNow = async () => {
  const asked = Date.now() / 1000;
  const { state, lastRunAt } = (await (await fetch(`${agents}/health/background`)).json()).processes.find((p) => p.key === 'workflow_worker');
  return { state, atLeast: asked - lastRunAt, atMost: Date.now() / 1000 - lastRunAt };
};
/** True when the state is the one the worker's age gives. */
const rightFor = ({ state, atLeast, atMost }) =>
  state === 'running' ? atLeast <= LATE_AFTER_S : state === 'late' ? atMost > LATE_AFTER_S && atLeast <= STOPPED_AFTER_S : state === 'stopped' && atMost > STOPPED_AFTER_S;
/** The Processes table, with its pager. */
const processTable = (page) => page.locator('section, div').filter({ has: page.getByTestId('table-pager') }).filter({ has: page.locator('[data-testid^="state-"]') }).last();
/** Shows the Processes table's rows on one page, so a refresh in the middle of the reading cannot move it. */
async function onOnePage(page) {
  await processTable(page).getByRole('combobox', { name: 'Rows per page' }).click();
  await page.getByRole('option').last().click();
  await processTable(page).getByText('Page 1 of 1', { exact: true }).waitFor();
}
/** Every process with a row in the Processes table. */
const processesShown = (page) =>
  processTable(page).locator('[data-testid^="state-"]').evaluateAll((all) => all.map((e) => e.getAttribute('data-testid').slice('state-'.length)));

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
  await page.screenshot({ path: join(SHOTS, `${name}-1280.png`), fullPage: true });
  await page.setViewportSize({ width: 400, height: 800 });
  await page.waitForTimeout(400);
  await page.screenshot({ path: join(SHOTS, `${name}-400.png`), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 900 });
}

async function signIn(browser, consoleUrl, email) {
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  page.setDefaultTimeout(60_000);
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

await withUiStack(
  async (consoleUrl, stack) => {
    const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
    const N = { Authorization: `Bearer ${await tokenFor(NADIA)}`, 'X-Team-Id': 'team_security' };
    const browser = await chromium.launch();
    const errors = [];
    try {
      const admin = await signIn(browser, consoleUrl, WANJIRU);
      current = admin;
      admin.on('pageerror', (e) => errors.push(e.message));

      await step('1 an account admin sees every listed process, the sweeper running', async () => {
        await admin.goto(`${consoleUrl}/logs/background`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        // The page asks again on its own, so a sweeper whose first pass is under way turns Running in front of the admin.
        await admin.getByTestId('state-sweeper').getByText('Running', { exact: true }).waitFor({ timeout: 120_000 });
        await onOnePage(admin);
        const wide = await processesShown(admin);
        await admin.setViewportSize({ width: 400, height: 800 });
        await processTable(admin).getByText('Page 1 of 1', { exact: true }).waitFor();
        const narrow = await processesShown(admin);
        await admin.setViewportSize({ width: 1280, height: 900 });
        await shots(admin, 'background');
        const wrong = [wide, narrow].map((shown) => ({ missing: LISTED.filter((k) => !shown.includes(k)), twice: shown.filter((k, i) => shown.indexOf(k) !== i) }));
        check('1 an account admin sees every listed process, the sweeper running', LISTED.length > 0 && wrong.every((w) => !w.missing.length && !w.twice.length), { listed: LISTED.length, wide: wide.length, narrow: narrow.length, wrong });
      });

      await step('2 a builder is told the page is for account admins, and the API answers 404', async () => {
        const james = await signIn(browser, consoleUrl, JAMES);
        current = james;
        await james.goto(`${consoleUrl}/logs/background`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await james.getByTestId('background-admin-only').waitFor({ timeout: 60_000 });
        const api = await fetch(`${agents}/v1/background`, { headers: J });
        await shots(james, 'background-builder');
        check('2 a builder is told the page is for account admins, and the API answers 404', api.status === 404, { status: api.status });
        await james.context().close();
        current = admin;
      });

      await step('3 a stopped worker reads late after two gaps and stopped after five', async () => {
        const worker = await stack.startWorker();
        const seen = [];
        const until = async (wanted) => {
          for (const end = Date.now() + 120_000; Date.now() < end; await sleep(1000)) {
            seen.push(await workerNow());
            if (seen.at(-1).state === wanted) return true;
          }
          return false;
        };
        const running = await until('running');
        await worker.stop();
        const late = await until('late');
        const stopped = await until('stopped');
        // Judged by the worker's own last run, so neither a slow stop nor a slow read moves the line.
        const wrong = seen.filter((s) => s.state !== 'not_reported' && !rightFor(s));
        check('3 a stopped worker reads late after two gaps and stopped after five', running && late && stopped && wrong.length === 0, { running, late, stopped, wrong: wrong.slice(0, 5) });
      });

      await step('4 a deleted file is purged by the event workflow and the job shows on the page and in Operations Activity only', async () => {
        const body = Buffer.from(`uc-516 ${Date.now()}\n`);
        const ticket = await data(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'uc516.txt', size: body.length, mime: 'text/plain', purpose: 'case_attachment' }) }));
        await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...J, ...ticket.headers }, body });
        const file = (await data(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers: J }))).file;
        await data(await fetch(`${files}/v1/files/bulk-delete`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ ids: [file.id] }) }));
        const jobOf = async (who) => (await data(await fetch(`${agents}/v1/activity?page=1&pageSize=25&kind=background`, { headers: who }))).data;
        let mine = [];
        for (let i = 0; i < 60 && mine.length === 0; i++) {
          mine = (await jobOf(J)).filter((r) => r.source.id === 'event_workflows' && r.title === PURGE);
          if (mine.length === 0) await sleep(1000);
        }
        const theirs = (await jobOf(N)).filter((r) => r.source.id === 'event_workflows' && r.teamId === 'team_ops');
        await admin.goto(`${consoleUrl}/logs/background`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByText(mine[0]?.title ?? 'never').first().waitFor({ timeout: 60_000 });
        const team = await admin.locator('tr', { hasText: mine[0].title }).first().innerText();
        await shots(admin, 'background-job');
        const [james, nadia] = [await signIn(browser, consoleUrl, JAMES), await signIn(browser, consoleUrl, NADIA)];
        const [his, hers] = await Promise.all([backgroundJobsOf(james, consoleUrl), backgroundJobsOf(nadia, consoleUrl)]);
        const purges = [his, hers].map((rows) => rows.filter((t) => t.includes(PURGE)).length);
        check('4 a deleted file is purged by the event workflow and the job shows on the page and in Operations Activity only', mine.length === 1 && theirs.length === 0 && team.includes('Operations') && purges[0] === 1 && purges[1] === 0, { purges, mine: mine.map((r) => [r.title, r.teamId]), theirs: theirs.length, row: team.replace(/\s+/g, ' ') });
      });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { demo: true, platform: true },
);
finish();
