// uc-994 a document says what it is and what it claims, ui layer: docs/usecases/kb-service/a-document-says-what-it-is.md.
// One note is pushed to a source whose card step runs on the fake OpenAI; once its AI steps are approved the rebuild writes
// the card, and the run sheet in Sync history lists that run's model calls by step under its total.
import { readFileSync } from 'node:fs';
import { KB_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const MEMBER = 'r.menon@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const NOTE = 'Written by the Finance team on 2026-11-02. Refunds over 500 dollars are approved by the finance lead. Smaller refunds are approved by the shift manager.';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

async function signIn(browser, email, consoleUrl, errors) {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const call = async (method, path, body) => (await (await fetch(`${kb}${path}`, { method, headers: H, body: body && JSON.stringify(body) })).json()).data;
      const base = await call('POST', '/v1/knowledge-bases', { name: `Finance ${TAG}`, owner: JAMES });
      const src = await call('POST', '/v1/sources', { type: 'push', name: `Policies ${TAG}`, kbIds: [base.id] });
      await call('PATCH', `/v1/sources/${src.id}`, { ingest: { strategies: ['structure', 'faq', 'card'], model: 'default' } });
      await call('POST', `/v1/sources/${src.id}/items`, { name: 'refunds.md', title: 'Refund policy', text: NOTE });
      await call('POST', `/v1/sources/${src.id}/ai-approval`, { decision: 'approve' });
      let run;
      for (let i = 0; i < 120 && !run; i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        const listed = await call('GET', `/v1/sources/${src.id}/runs`);
        const runs = Array.isArray(listed) ? listed : (listed?.data ?? listed?.items ?? []);
        run = runs.find((r) => r.status !== 'running' && (r.counts?.['modelCalls.card'] ?? 0) > 0);
      }
      check('1 the approved rebuild ran the card step and counts its calls by step', !!run, run?.counts);
      if (!run) return;
      const want = run.counts['modelCalls.card'];

      const sheet = async (page, width) => {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await page.goto(`${consoleUrl}/data/sources/${src.id}?tab=history&run=${run.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const body = page.getByTestId('run-sheet');
        await body.waitFor({ timeout: 60_000 });
        const rows = await page.getByTestId('run-model-step').allInnerTexts();
        const wide = await page.evaluate(() => document.documentElement.scrollWidth);
        return { rows: rows.map((r) => r.replace(/\s+/g, ' ').trim()), wide };
      };
      const shows = ({ rows, wide }, width) => rows.some((r) => /^cards\b/i.test(r) && r.includes(`${want} call`)) && wide <= width;

      const admin = await signIn(browser, JAMES, consoleUrl, errors);
      const a1440 = await sheet(admin, 1440);
      const a390 = await sheet(admin, 390);
      check('2 an admin sees the card calls under Model use at 1440 and at 390, with no sideways scroll', shows(a1440, 1440) && shows(a390, 390), { a1440, a390, want });
      // A scanned file is read in the background, so its card calls are made after the run that left it reading.
      const listRuns = async () => { const l = await call('GET', `/v1/sources/${src.id}/runs`); return Array.isArray(l) ? l : (l?.data ?? l?.items ?? []); };
      const cards = (r) => r.counts?.['modelCalls.card'] ?? 0;
      const before = new Map((await listRuns()).map((r) => [r.id, cards(r)]));
      const scan = readFileSync(new URL('../../../../packages/ops_ingest/tests/fixtures/scanned.pdf', import.meta.url)).toString('base64');
      const { item } = await call('POST', `/v1/sources/${src.id}/items`, { name: 'site-scan.pdf', content: scan, mime: 'application/pdf' });
      let late;
      for (let i = 0; i < 180 && !late; i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        if ((await call('GET', `/v1/items/${item.id}`)).status !== 'indexed') continue;
        late = (await listRuns()).find((r) => r.status !== 'running' && cards(r) > (before.get(r.id) ?? 0));
      }
      let lateShown = [];
      if (late) {
        await admin.setViewportSize({ width: 1440, height: 900 });
        await admin.goto(`${consoleUrl}/data/sources/${src.id}?tab=history&run=${late.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByTestId('run-sheet').waitFor({ timeout: 60_000 });
        lateShown = (await admin.getByTestId('run-model-step').allInnerTexts()).map((r) => r.replace(/\s+/g, ' ').trim());
      }
      check('4 the model calls of a file read after its sync show on a run sheet', !!late && lateShown.some((r) => /^cards\b/i.test(r) && r.includes(`${cards(late)} call`)), { late: late?.counts, lateShown });

      // A kept page number footer ran into the next page's words ("Page 1 of 3 adjusters within five minutes").
      const footed = readFileSync(new URL('../../../../services/kb-service/tests/fixtures/page-footers.pdf', import.meta.url)).toString('base64');
      const { item: paged } = await call('POST', `/v1/sources/${src.id}/items`, { name: 'footed.pdf', content: footed, mime: 'application/pdf' });
      for (let i = 0; i < 120 && (await call('GET', `/v1/items/${paged.id}`)).status !== 'indexed'; i += 1) await new Promise((r) => setTimeout(r, 1000));
      await admin.setViewportSize({ width: 1440, height: 900 });
      await admin.goto(`${consoleUrl}/data/knowledge/documents/${paged.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const text = admin.getByTestId('document-text');
      const words = async () => (await text.locator('[data-block]').allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
      await text.locator('[data-block]').first().waitFor({ timeout: 60_000 });
      const first = await words();
      await admin.getByTestId('document-page-next').click();
      await text.getByText('adjusters within').first().waitFor({ timeout: 60_000 });
      const second = await words();
      const merged = (t) => /Page \d+ of \d+/.test(t) && t.replace(/Page \d+ of \d+/g, '').trim() !== '';
      check(
        '5 a kept page number footer is a block of its own, and the next page\'s words start a clean block',
        ![...first, ...second].some(merged) && second.some((t) => t.startsWith('adjusters within') || t.includes('to the adjusters within')),
        { first, second },
      );

      const tidy = await call('POST', '/v1/sources', { type: 'push', name: `Tidied ${TAG}`, kbIds: [base.id] });
      await call('PATCH', `/v1/sources/${tidy.id}`, { cleaning: { furniture: true } });
      const { item: cleaned } = await call('POST', `/v1/sources/${tidy.id}/items`, { name: 'footed-tidy.pdf', content: footed, mime: 'application/pdf' });
      for (let i = 0; i < 120 && (await call('GET', `/v1/items/${cleaned.id}`)).status !== 'indexed'; i += 1) await new Promise((r) => setTimeout(r, 1000));
      await admin.goto(`${consoleUrl}/data/knowledge/documents/${cleaned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await text.locator('[data-block]').first().waitFor({ timeout: 60_000 });
      const tidied = await words();
      check('6 with page furniture cleaned, the text view shows no page number footer', tidied.every((t) => !/Page \d+ of \d+/.test(t)), tidied);

      const member = await signIn(browser, MEMBER, consoleUrl, errors);
      const m1440 = await sheet(member, 1440);
      const m390 = await sheet(member, 390);
      check('3 a member sees the same rows at 1440 and at 390', shows(m1440, 1440) && shows(m390, 390), { m1440, m390 });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, kbModels: true, fakeModelRules: 'services/kb-service/tests/fixtures/card-fake-openai' },
);

finish();
