// uc-025 audit, ui layer: docs/usecases/platform-service/audit-log.md. A console signed in through platform-service
// (dev seed: Priya Shah admin, James Richardson builder and Maya Okafor approver, all on team_ops). Priya invites a new
// address, the newcomer accepts, and the audit log, read from platform-service, names both people and counts them. Each
// step is checked alone.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, as, publishReviewOn } from '../../lib/workflow_ui.mjs';

const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const TAG = Math.random().toString(36).slice(2, 7);
const NEWCOMER = `audited.${TAG}@harborpine.example`;
const NAME = `Audited ${TAG.toUpperCase()}`;
const WHY = 'The daily limit is missing';
const literal = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const KEY = 'ops-platform-session';
const stored = (page) => page.evaluate((k) => JSON.parse(localStorage.getItem(k) ?? 'null'), KEY);

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

async function signIn(browser, consoleUrl, email, errors) {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

/** James asks to publish three agents; Maya approves one, rejects one and sends the third back, which James asks for again
 * and takes back. Sent through the API: uc-218 and uc-265
 * drive the decision in the console, and this use case reads what the log says of it. */
async function decisions() {
  await publishReviewOn({ agents: 'always' });
  const send = async (who, path, body) => (await (await fetch(`http://127.0.0.1:${AGENTS_PORT}${path}`, { method: 'POST', headers: await as(who), body: JSON.stringify(body) })).json()).data;
  const asked = [];
  for (const name of [`Card disputes ${TAG}`, `Fee waivers ${TAG}`, `Loan letters ${TAG}`]) {
    const agent = await send(JAMES, '/v1/agents', { name, role: 'Answers' });
    asked.push({ name, id: agent.id, request: (await send(JAMES, `/v1/agents/${agent.id}/publish-requests`, { version: 1 })).id });
  }
  await send(MAYA, `/v1/publish-requests/${asked[0].request}/decision`, { decision: 'approved' });
  await send(MAYA, `/v1/publish-requests/${asked[1].request}/decision`, { decision: 'rejected', reason: WHY });
  await send(MAYA, `/v1/publish-requests/${asked[2].request}/decision`, { decision: 'returned', reason: WHY });
  const again = await send(JAMES, `/v1/agents/${asked[2].id}/publish-requests`, { version: 1 });
  await send(JAMES, `/v1/publish-requests/${again.id}/withdraw`, {});
  return asked.map((a) => a.name);
}

await withUiStack(
  async (consoleUrl, stack) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      // The worker carries what agents-service records to the audit log.
      await stack.startWorker();
      const [approved, rejected, returned] = await decisions();
      // The invite and the join are set up through the API under a session of its own (uc-023 drives them through the
      // console). Priya's console session opens after them: a token issued before the team changed is stale, and renewing
      // it while the page loads is not what this use case checks.
      const setup = await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: 'p.shah@harborpine.example', password: 'northfield-demo' }) });
      const token = (await setup.json()).data.token;
      const H = { Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const sent = await (await fetch(`${platform}/v1/settings/members/invite`, { method: 'POST', headers: H, body: JSON.stringify({ emails: [NEWCOMER], role: 'viewer' }) })).json();
      const link = sent.data.invites[0].token;
      await fetch(`${platform}/v1/invites/${link}/accept`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: NAME }) });
      const priya = await signIn(browser, consoleUrl, 'p.shah@harborpine.example', errors);

      // 1. The audit log names Priya on the invite and the newcomer on the join, each with its summary.
      await step('1 the audit log names who invited and who joined', async () => {
        const read = priya.waitForResponse((r) => r.url().startsWith(`${platform}/v1/audit?`), { timeout: 60_000 });
        await priya.goto(`${consoleUrl}/logs/audit`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const res = await read;
        const invited = priya.getByRole('row', { name: new RegExp(`Invited ${literal(NEWCOMER)} as viewer`) });
        const joined = priya.getByRole('row', { name: new RegExp(`${literal(NEWCOMER)} accepted the invitation`) });
        await invited.waitFor({ timeout: 60_000 });
        const inv = await invited.innerText();
        const join = await joined.innerText();
        const exportShown = await priya.getByRole('button', { name: /^Export/ }).count();
        check('1 the audit log names who invited and who joined', res.status() === 200 && exportShown === 1 && inv.includes('Priya Shah') && inv.includes('Invited') && join.includes(NAME) && join.includes('accepted the invitation and joined'), { inv: inv.replace(/\s+/g, ' '), join: join.replace(/\s+/g, ' ') });
      });

      // 2. Access changes is counted by the service and lists only member and key entries.
      await step('2 Access changes counts and lists member entries only', async () => {
        const tab = priya.getByRole('tab', { name: /Access changes · \d+/ }).or(priya.getByRole('button', { name: /Access changes · \d+/ })).first();
        const label = await tab.innerText();
        const n = Number(label.match(/· (\d+)/)?.[1] ?? 0);
        const read = priya.waitForResponse((r) => r.url().startsWith(`${platform}/v1/audit?`) && r.url().includes('view=access'), { timeout: 60_000 });
        await tab.click();
        const body = await (await read).json();
        const actions = new Set(body.data.data.map((e) => e.action.split('.')[0]));
        check('2 Access changes counts and lists member entries only', n >= 2 && body.data.viewCounts.access === n && [...actions].every((a) => a === 'member' || a === 'key'), { label, actions: [...actions] });
      });

      // 3. Export downloads the file platform-service writes for the view on screen: one request, one CSV.
      await step('3 Export downloads the audit log as a CSV file', async () => {
        const asked = priya.waitForRequest((r) => r.url().startsWith(`${platform}/v1/audit/export?`), { timeout: 60_000 });
        const saved = priya.waitForEvent('download', { timeout: 60_000 });
        await priya.getByRole('button', { name: /^Export/ }).click();
        const url = new URL((await asked).url());
        const file = await saved;
        const path = await file.path();
        const text = path ? (await import('node:fs')).readFileSync(path, 'utf8') : '';
        check(
          '3 Export downloads the audit log as a CSV file',
          url.searchParams.get('format') === 'csv' && url.searchParams.get('view') === 'access' && /^audit-log-\d{4}-\d{2}-\d{2}\.csv$/.test(file.suggestedFilename()) && text.startsWith('at,actorName,actorEmail') && text.includes(NEWCOMER),
          { asked: url.search, name: file.suggestedFilename(), head: text.slice(0, 200) },
        );
      });

      // 6. A publish that was reviewed reads in Publishes and approvals: who asked, who decided, and why.
      await step('6 Publishes and approvals says who asked, who decided and why', async () => {
        const row = (text) => priya.getByRole('row', { name: new RegExp(literal(text)) });
        const said = [
          [`Asked to publish agent ${approved} v1`, 'James Richardson', 'Requested'],
          [`Approved the request to publish agent ${approved} v1`, 'Maya Okafor', 'Approved'],
          [`Published agent ${approved} v1`, 'Maya Okafor', 'Published'],
          [`Rejected the request to publish agent ${rejected} v1: ${WHY}`, 'Maya Okafor', 'Rejected'],
        ];
        const tab = priya.getByRole('tab', { name: /^Publishes and approvals/ }).or(priya.getByRole('button', { name: /^Publishes and approvals/ })).first();
        // The entries reach the log a moment after the publish, so the page is opened again until the last is there.
        for (let i = 0; i < 10; i++) {
          await priya.goto(`${consoleUrl}/logs/audit`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await tab.click({ timeout: 60_000 });
          if (await row(said[3][0]).first().waitFor({ timeout: 6_000 }).then(() => true, () => false)) break;
        }
        const read = [];
        for (const [text] of said) read.push((await row(text).allInnerTexts()).map((t) => t.replace(/\s+/g, ' ')));
        check('6 Publishes and approvals says who asked, who decided and why', read.every((r, i) => r.length === 1 && r[0].includes(said[i][1]) && r[0].includes('Agent')), read);
      });

      // 7. The opened row of a request sent back gives its reason in a block of its own; one taken back has none to give.
      await step('7 an opened row shows the reason, and no Reason block when there is none', async () => {
        const opened = async (text) => {
          await priya.getByRole('row', { name: new RegExp(literal(text)) }).first().click({ timeout: 60_000 });
          const sheet = priya.getByTestId('audit-sheet').filter({ hasText: text });
          await sheet.getByText('Request id').waitFor({ timeout: 30_000 });
          const heading = sheet.getByRole('heading', { name: 'Reason', exact: true });
          const seen = { blocks: await heading.count(), text: (await sheet.innerText()).replace(/\s+/g, ' ') };
          await priya.keyboard.press('Escape');
          await sheet.waitFor({ state: 'hidden', timeout: 30_000 });
          return seen;
        };
        const back = await opened(`Sent back the request to publish agent ${returned} v1`);
        const taken = await opened(`Withdrew the request to publish agent ${returned} v1`);
        check(
          '7 an opened row shows the reason, and no Reason block when there is none',
          back.blocks === 1 && back.text.includes(`Reason ${WHY}`) && taken.blocks === 0 && !/no reason given/i.test(taken.text),
          { back, taken },
        );
      });

      // 4. James, a builder, reads the log as Priya does: a builder holds audit.view, so the service answers 200 and
      // the page lists the entries and offers Export.
      await step('4 a builder reads the audit log', async () => {
        const james = await signIn(browser, consoleUrl, 'j.richardson@harborpine.example', errors);
        const read = james.waitForResponse((r) => r.url().startsWith(`${platform}/v1/audit?`), { timeout: 60_000 });
        await james.goto(`${consoleUrl}/logs/audit`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const res = await read;
        await james.getByRole('row', { name: new RegExp(`Invited ${literal(NEWCOMER)} as viewer`) }).waitFor({ timeout: 60_000 });
        const told = await james.getByTestId('audit-admin-only').count();
        const exportOffered = await james.getByRole('button', { name: /^Export/ }).count();
        check('4 a builder reads the audit log', res.status() === 200 && told === 0 && exportOffered === 1, { status: res.status(), told, exportOffered });
      });

      // 5. Maya, an approver, does not hold audit.view: she is told the log is for admins, and platform-service refuses her.
      await step('5 an approver is told only an admin reads the log', async () => {
        const maya = await signIn(browser, consoleUrl, 'm.okafor@harborpine.example', errors);
        await maya.goto(`${consoleUrl}/logs/audit`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const said = await maya.getByTestId('audit-admin-only').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const t = (await stored(maya))?.token;
        const r = await fetch(`${platform}/v1/audit`, { headers: { Authorization: `Bearer ${t}`, 'X-Team-Id': 'team_ops' } });
        // An export of the log is offered to the people who may read it, not to a person told they may not.
        const exportOffered = await maya.getByRole('button', { name: /^Export/ }).count();
        check('5 an approver is told only an admin reads the log', said && r.status === 403 && exportOffered === 0, { said, status: r.status, exportOffered });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
