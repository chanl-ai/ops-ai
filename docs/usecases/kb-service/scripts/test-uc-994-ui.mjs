// uc-994 a document says what it is and what it claims, ui layer: docs/usecases/kb-service/a-document-says-what-it-is.md.
// One note is pushed to a source whose card step runs on the fake OpenAI; once its AI steps are approved the rebuild writes
// the card, and the run sheet in Sync history lists that run's model calls by step under its total.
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
