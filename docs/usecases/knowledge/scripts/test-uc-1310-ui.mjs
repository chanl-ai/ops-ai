// uc-1310 See a failed job and try it again from one page, ui layer: the Jobs page (/work/jobs).
// Two teams: James (builder) in Operations and an invited builder in Card Services, with the workspace admin over both.
// Operations has a workflow, Refund, with one web request to a small https server this script starts, which answers as
// told: at once, only when released, or with a 500. The numbered checks are the steps a person takes on the page.
// The reading of a 40-page packet.pdf runs only while GET /v1/jobs names documents-service in `sources`; otherwise the
// script says so and goes on with the workflow run. Knowledge syncs are not listed yet, and the output says that too.
// Step 6, the count of failed jobs, is on no screen: the api and sdk layers read it.
// Screenshots go to evidenceDir('1310', 'screens') and, at both widths, to the knowledge media folder.
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:https';
import { networkInterfaces, tmpdir } from 'node:os';
import { join } from 'node:path';

import { AGENTS_PORT, DOCUMENTS_PORT, FILES_PORT, INVITED_PASSWORD, PLATFORM_PORT, TOOLS_PORT, approveToolReview, check, chromium, consoleSignIn, evidenceDir, finish, invitePerson, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

import { JAMES, PASSWORD, as, saveAndPublish, start, until } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const documents = `http://127.0.0.1:${DOCUMENTS_PORT}`;
const ADMIN = 'w.kamau@harborpine.example';
const SAM = 's.adeyemi@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const B_MEMBER = 'jobs.member@harborpine.example';
const B_TEAM = 'team_cards';
const HOST = 'refunds.harborpine.test';
const OPERATION = 'send_refund_1310';
const REPLY_SECRET = 'uc1310-account-4471-9902-not-found';
const SHOTS = evidenceDir('1310', 'screens');
const PAGE_SIZE = 25;

/** The outside system Refund calls, on this machine's private address with its own certificate. */
async function refundServer() {
  const address = Object.values(networkInterfaces()).flat().find((n) => n && n.family === 'IPv4' && !n.internal)?.address;
  if (!address) throw new Error('setup: no private address to serve the refunds system on');
  const dir = mkdtempSync(join(tmpdir(), 'uc1310-'));
  const ca = join(dir, 'refunds.crt');
  const key = join(dir, 'refunds.key');
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', `/CN=${HOST}`, '-addext', `subjectAltName=DNS:${HOST}`, '-keyout', key, '-out', ca], { stdio: 'ignore' });
  const held = [];
  const state = {
    mode: 'ok',
    /** Answers the held requests, and every later one at once. A call is given up after 8 s and tried three times, so release within 20 s of the start. */
    release() {
      state.mode = 'ok';
      for (const send of held.splice(0)) send();
    },
  };
  const server = createServer({ key: readFileSync(key), cert: readFileSync(ca) }, (req, res) => {
    const answer = (status, body) => {
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(body));
    };
    if (state.mode === 'fail') return answer(500, { error: REPLY_SECRET });
    if (state.mode === 'hold') return void held.push(() => answer(200, { sent: true }));
    return answer(200, { sent: true });
  });
  await new Promise((done) => server.listen(0, address, done));
  return { server, state, ca, address, port: server.address().port };
}

/** A PDF of `pages` pages, each with a line of text. */
function packet(pages) {
  const objects = ['<< /Type /Catalog /Pages 2 0 R >>', `<< /Type /Pages /Count ${pages} /Kids [${Array.from({ length: pages }, (_, i) => `${4 + i * 2} 0 R`).join(' ')}] >>`, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
  for (let i = 0; i < pages; i++) {
    const text = `BT /F1 12 Tf 72 720 Td (Packet page ${i + 1}) Tj ET`;
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents ${5 + i * 2} 0 R >>`);
    objects.push(`<< /Length ${text.length} >>\nstream\n${text}\nendstream`);
  }
  let body = '%PDF-1.4\n';
  const offsets = objects.map((o, i) => {
    const at = body.length;
    body += `${i + 1} 0 obj\n${o}\nendobj\n`;
    return at;
  });
  const xref = body.length;
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.map((at) => `${String(at).padStart(10, '0')} 00000 n \n`).join('')}trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(body, 'latin1');
}

async function call(method, url, headers, body) {
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const reply = await r.json().catch(() => ({}));
  return { status: r.status, data: reply.data, error: reply.error };
}

const need = (r, what) => {
  if (r.status >= 300 || r.data === undefined) throw new Error(`setup: ${what}: ${r.status} ${JSON.stringify(r.error ?? null).slice(0, 300)}`);
  return r.data;
};

async function upload(headers, name, body) {
  const ticket = need(await call('POST', `${files}/v1/files/uploads`, headers, { name, size: body.length, mime: 'application/pdf', purpose: 'case_attachment' }), 'upload ticket');
  const put = await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...headers, ...ticket.headers }, body });
  if (put.status !== 204) throw new Error(`setup: the upload of ${name} answered ${put.status}`);
  return need(await call('POST', `${files}/v1/files/uploads/${ticket.fileId}/complete`, headers), 'upload').file;
}

/** Headers for the invited Card Services builder, whose password is the invitation's. */
async function memberOfB() {
  const signed = need(await call('POST', `${platform}/v1/auth/sign-in`, { 'Content-Type': 'application/json' }, { email: B_MEMBER, password: INVITED_PASSWORD }), 'the other team signs in');
  return { Authorization: `Bearer ${signed.token}`, 'X-Team-Id': B_TEAM, 'Content-Type': 'application/json' };
}

/** The web request, published: an http module with one read, reviewed by Security, its host on the egress list. */
async function webRequest(james, refunds) {
  const sam = await as(SAM, 'team_security');
  need(await call('POST', `${tools}/v1/egress/hosts`, sam, { value: HOST, note: 'uc-1310' }), 'egress host');
  need(await call('POST', `${tools}/v1/egress/ranges`, sam, { value: `${refunds.address}/32`, note: 'uc-1310' }), 'egress range');
  const module = need(await call('POST', `${tools}/v1/tool-modules/blank`, james, { displayName: 'Refunds', name: 'refunds-1310', type: 'http' }), 'module');
  need(await call('POST', `${tools}/v1/tool-modules/${module.id}/operations`, james, { name: OPERATION, description: 'Send a refund', access: 'read', method: 'GET', url: `https://${HOST}/refunds` }), 'operation');
  need(await call('POST', `${tools}/v1/tool-modules/${module.id}/reviews`, james, { note: 'uc-1310' }), 'module review');
  await approveToolReview(module.id, await as(NADIA, 'team_security'), james);
  const offered = await until(async () => ((await call('GET', `${agents}/v1/tools/options?search=${OPERATION}`, james)).data?.data ?? []).some((o) => o.id === OPERATION), 60);
  if (!offered) throw new Error('setup: the operation never reached the tool directory');
}

const node = (id, type, parameters = {}, name = id) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });

const REFUND = {
  schemaVersion: 2,
  id: 'uc1310_refund',
  name: 'Refund',
  nodes: [node('start', 'ops.trigger.request'), node('send', 'ops.action.tool', { operation: OPERATION, input: {} }, 'Send the refund'), node('sent', 'ops.flow.end', { outcome: 'sent' }), node('failed', 'ops.flow.end', { outcome: 'not_sent', result: 'failed' })],
  connections: [wire('start', 'payload', 'send'), wire('send', 'ok', 'sent'), wire('send', 'refused', 'failed'), wire('send', 'error', 'failed')],
};
const quick = (id, name) => ({ schemaVersion: 2, id, name, nodes: [node('start', 'ops.trigger.request'), node('done', 'ops.flow.end', { outcome: 'done' })], connections: [wire('start', 'payload', 'done')] });

let current;
async function step(name, body) {
  try {
    await body();
  } catch (e) {
    mkdirSync(SHOTS, { recursive: true });
    if (current) await current.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => undefined);
    check(name, false, String(e).slice(0, 400));
  }
}

const sheetOf = (page) => page.getByTestId('job-sheet');
const stateIn = async (scope) => (await scope.getByTestId('job-state').first().innerText()).trim();

async function openJob(page, consoleUrl, id) {
  current = page;
  await page.goto(`${consoleUrl}/work/jobs?job=${encodeURIComponent(id)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await sheetOf(page).getByTestId('job-state').waitFor({ timeout: 60_000 });
}

/** The panel's state, waited for without a reload. */
const becomes = (page, state, seconds = 120) => until(async () => (await stateIn(sheetOf(page))) === state, seconds);

/** What the panel shows beside `label`. */
async function field(page, label) {
  const row = sheetOf(page).locator('[class*="@container/field"]').filter({ has: page.getByText(label, { exact: true }) });
  return ((await row.first().textContent()) ?? '').slice(label.length).trim();
}

const rowIds = async (page) => (await page.locator('[data-testid^="job-row-"]').evaluateAll((rows) => rows.map((r) => r.getAttribute('data-testid')))).map((id) => id.slice('job-row-'.length));

/** Stops the process serving `port` (it answers nothing until resumed); returns how to resume it. */
function silence(port) {
  const pids = execFileSync('lsof', ['-ti', `tcp:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8' }).split('\n').filter(Boolean).map(Number);
  for (const pid of pids) process.kill(pid, 'SIGSTOP');
  return () => {
    for (const pid of pids) process.kill(pid, 'SIGCONT');
  };
}

const refunds = await refundServer();

try {
  await withUiStack(
    async (consoleUrl, stack) => {
      await stack.startWorker();
      mkdirSync(SHOTS, { recursive: true });
      // An invite ends the sign-ins made before it, so James signs in after it.
      await invitePerson(ADMIN, B_MEMBER, 'builder', B_TEAM);
      const james = await as(JAMES);
      await webRequest(james, refunds);
      const published = await saveAndPublish(james, REFUND);
      if (!published.live) throw new Error(`setup: Refund is not live: ${JSON.stringify(published.asked).slice(0, 300)}`);
      const sources = need(await call('GET', `${platform}/v1/jobs`, james), 'the jobs list').sources;
      const readings = sources.includes('documents');
      if (!readings) console.log('note: GET /v1/jobs does not list documents-service yet, so the reading of packet.pdf is not run; steps 1, 2 and 9 run with the workflow run alone.');
      if (!sources.includes('kb')) console.log('note: knowledge syncs are not listed yet, so no sync is started in step 1.');

      const browser = await chromium.launch();
      const errors = [];
      try {
        const member = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
        const jobsOf = async () => (await call('GET', `${platform}/v1/jobs?pageSize=100`, james)).data?.data ?? [];
        const runs = async () => (await call('GET', `${agents}/v1/runs?workflowId=${REFUND.id}`, james)).data?.pagination?.total;
        let slow;
        let failed;

        await step('1 a running job shows with its name, team and starter', async () => {
          current = member;
          // Opened once before the run starts, so the first load of the page takes none of the held run's time.
          await member.goto(`${consoleUrl}/work/jobs`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await member.getByTestId('jobs-since').waitFor({ timeout: 60_000 });
          let reading;
          if (readings) {
            const file = await upload(james, 'packet.pdf', packet(40));
            need(await call('POST', `${documents}/v1/documents/readings`, james, { fileId: file.id, ocr: 'auto' }), 'the reading');
            reading = (await jobsOf()).find((j) => j.kind === 'document_reading');
          }
          refunds.state.mode = 'hold';
          slow = `agents:${await start(james, REFUND.id, {})}`;
          await member.goto(`${consoleUrl}/work/jobs`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const rows = await Promise.all([slow, ...(reading ? [reading.id] : [])].map(async (id) => {
            const row = member.getByTestId(`job-row-${id}`);
            await row.waitFor({ timeout: 60_000 });
            return { state: await stateIn(row), text: await row.innerText() };
          }));
          check('1 a running job shows with its name, team and starter', ['Waiting', 'Running'].includes(rows[0].state) && rows[0].text.includes('Refund') && rows.every((r) => r.text.includes('Operations') && r.text.includes('James Richardson')), rows);
          // The reading may have ended by now: 40 pages of text are read in seconds.
          if (readings) check('1 the reading is listed with its name', !!rows[1]?.text.includes('packet.pdf'), rows);
          check('1 the page says knowledge syncs are not listed', sources.includes('kb') || (await member.getByTestId('jobs-no-knowledge').count()) === 1, sources);
          await shootBothWidths(member, 'knowledge', 'uc-1310-list', async () => void (await member.getByTestId(`job-row-${slow}`).waitFor()));
          await member.setViewportSize({ width: 1440, height: 1000 });
          refunds.state.release();
        });

        await step('2 it becomes done without a reload, with its finish time and time taken', async () => {
          refunds.state.mode = 'hold';
          const ending = `agents:${await start(james, REFUND.id, {})}`;
          await openJob(member, consoleUrl, ending);
          const running = await becomes(member, 'Running', 20);
          refunds.state.release();
          const done = await becomes(member, 'Done');
          const finished = await field(member, 'Finished');
          const taken = await field(member, 'Time taken');
          check('2 it becomes done without a reload, with its finish time and time taken', !!running && !!done && finished !== '—' && taken !== '—', { running, done, finished, taken });
          if (readings) {
            const reading = (await jobsOf()).find((j) => j.kind === 'document_reading');
            await openJob(member, consoleUrl, reading.id);
            const read = await becomes(member, 'Done');
            const progress = await field(member, 'Progress');
            check('2 the reading shows 40 of 40 pages', !!read && progress === '40 of 40 pages', { read, progress });
          }
        });

        await step('3 a run whose web request answers 500 is failed, with a sentence and none of the reply', async () => {
          refunds.state.mode = 'fail';
          failed = `agents:${await start(james, REFUND.id, {})}`;
          await openJob(member, consoleUrl, failed);
          const ended = await becomes(member, 'Failed');
          const reason = await field(member, 'Reason');
          const shown = (await sheetOf(member).textContent()) ?? '';
          check('3 a run whose web request answers 500 is failed, with a sentence and none of the reply', !!ended && reason.length > 10 && !shown.includes(REPLY_SECRET), { ended, reason, leaked: shown.includes(REPLY_SECRET) });
          await shootBothWidths(member, 'knowledge', 'uc-1310-failed', async () => void (await sheetOf(member).getByTestId('job-error').waitFor()));
          await member.setViewportSize({ width: 1440, height: 1000 });
        });

        await step('4 Try again takes the same run to done, with no second run', async () => {
          refunds.state.mode = 'hold';
          const count = await runs();
          await openJob(member, consoleUrl, failed);
          await sheetOf(member).getByTestId('job-retry').click();
          const running = await becomes(member, 'Running', 20);
          refunds.state.release();
          const done = await becomes(member, 'Done');
          check('4 Try again takes the same run to done, with no second run', !!running && !!done && (await runs()) === count, { running, done, before: count, after: await runs() });
        });

        await step('5 Stop asks once, the run is cancelled and Try again is not offered', async () => {
          refunds.state.mode = 'hold';
          const stopped = `agents:${await start(james, REFUND.id, {})}`;
          await openJob(member, consoleUrl, stopped);
          await becomes(member, 'Running', 60);
          await sheetOf(member).getByTestId('job-stop').click();
          const asked = member.getByRole('dialog').filter({ hasText: 'Stop this job' }).last();
          await asked.getByRole('button', { name: 'Stop job' }).click();
          const cancelled = await becomes(member, 'Cancelled', 30);
          refunds.state.release();
          const again = await member.getByRole('dialog').filter({ hasText: 'Stop this job' }).getByRole('button', { name: 'Stop job' }).count();
          const retry = await sheetOf(member).getByTestId('job-retry').count();
          check('5 Stop asks once, the run is cancelled and Try again is not offered', !!cancelled && again === 0 && retry === 0, { cancelled, again, retry });
        });

        await step('7 the other team sees none of these jobs, and cannot open or retry one', async () => {
          const other = await consoleSignIn(browser, consoleUrl, B_MEMBER, INVITED_PASSWORD, errors);
          current = other;
          await other.goto(`${consoleUrl}/work/jobs`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await other.getByTestId('data-table-search').or(other.getByText('No jobs yet')).first().waitFor({ timeout: 60_000 });
          const listed = await rowIds(other);
          await other.goto(`${consoleUrl}/work/jobs?job=${encodeURIComponent(failed)}`, { waitUntil: 'domcontentloaded' });
          const notFound = await sheetOf(other).getByTestId('query-not-found').waitFor({ timeout: 60_000 }).then(() => true, () => false);
          const retried = await call('POST', `${platform}/v1/jobs/${encodeURIComponent(failed)}/retry`, await memberOfB());
          check('7 the other team sees none of these jobs, and cannot open or retry one', !listed.includes(failed) && !listed.includes(slow) && notFound && retried.status === 404, { listed, notFound, retry: retried.status });
          await other.context().close();
        });

        let admin;
        await step('8 the admin sees both teams in one list, newest first, and page 2 repeats nothing', async () => {
          const theirs = await memberOfB();
          const filler = quick('uc1310_reminder', 'Reminder');
          const notice = quick('uc1310_notice', 'Card notice');
          await saveAndPublish(james, filler);
          await saveAndPublish(theirs, notice);
          for (let i = 0; i < PAGE_SIZE; i++) await start(james, filler.id, {});
          await start(theirs, notice.id, {});
          const adminHeaders = await as(ADMIN);
          const all = need(await call('GET', `${platform}/v1/jobs?team=all&pageSize=100`, adminHeaders), 'every team');
          const newestFirst = all.data.every((j, i) => i === 0 || all.data[i - 1].queuedAt >= j.queuedAt);
          admin = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
          current = admin;
          await admin.goto(`${consoleUrl}/work/jobs`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await admin.getByTestId('jobs-team').click();
          await admin.getByRole('option', { name: 'All teams' }).click();
          await admin.getByText('Card Services').first().waitFor({ timeout: 60_000 });
          const first = await rowIds(admin);
          const asked = (r) => new URL(r.url()).pathname.endsWith('/v1/jobs') && new URL(r.url()).searchParams.get('page') === '2';
          const reply = admin.waitForResponse(asked, { timeout: 30_000 }).then(async (r) => ({ url: r.url(), status: r.status(), body: await r.text() }), (e) => ({ error: String(e) }));
          await admin.getByRole('button', { name: 'Go to next page' }).click();
          // While a page loads the table holds one row that says so and no job.
          const second = (await until(async () => {
            const ids = await rowIds(admin);
            return ids.length && ids[0] !== first[0] ? ids : undefined;
          }, 30)) ?? [];
          // The service's own answer says whether an empty page 2 is the list's fault or the screen's.
          if (!second.length) writeFileSync(join(SHOTS, 'step-8-page-2.json'), JSON.stringify(await reply, null, 2));
          const expected = all.data.map((j) => j.id);
          check('8 the admin sees both teams in one list, newest first, and page 2 repeats nothing', newestFirst && second.length > 0 && !second.some((id) => first.includes(id)) && [...first, ...second].join() === expected.slice(0, first.length + second.length).join(), { newestFirst, first: first.length, second: second.length });
        });

        await step('9 with a service silent the page names it and lists the rest', async () => {
          const [port, name] = readings ? [DOCUMENTS_PORT, 'Documents'] : [AGENTS_PORT, 'Workflows'];
          if (!readings) console.log('note: step 9 silences agents-service, the one service listed, so no other jobs remain to show.');
          const resume = silence(port);
          try {
            current = admin;
            await admin.reload({ waitUntil: 'domcontentloaded' });
            const line = admin.getByTestId('jobs-unreachable');
            await line.waitFor({ timeout: 60_000 });
            const said = (await line.innerText()).trim();
            const listed = await rowIds(admin);
            check('9 with a service silent the page names it and lists the rest', said === `${name} could not be reached. Its jobs are not listed.` && (!readings || listed.length > 0), { said, listed: listed.length });
          } finally {
            resume();
          }
        });

        check('no page errors', errors.length === 0, errors);
      } finally {
        await browser.close();
      }
    },
    { platform: true, tools: { gateway: true, env: { OPS_EGRESS_RESOLVE: JSON.stringify({ [HOST]: `${refunds.address}:${refunds.port}` }), OPS_EGRESS_CA_FILE: refunds.ca } } },
  );
} finally {
  refunds.server.closeAllConnections();
  refunds.server.close();
}

finish();
