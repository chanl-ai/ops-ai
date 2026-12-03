// uc-987 the second line reads the risk portfolio, a project hub and a draft, ui layer:
// docs/usecases/platform-service/the-second-line-reads-the-risk.md. The stack with risk_area on. Rhea, a viewer, finds
// AI Risk in the sidebar, reads the portfolio marked Sample data, opens the highest-risk project's hub from the projects
// table, then one assessment's draft, and follows a citation to its passage. Each page is shot at 1440 and 390 wide,
// light and dark, and must not scroll sideways at 390. On the draft Rhea's Accept, Rewrite and Ask are locked. Priya, an
// admin, then reads the same three pages at 1440 and 390, opens the overview and switches its heat map's metric, asks
// the hub's risk knowledge and gets a cited answer, and on the draft accepts, rewrites, regenerates and asks; each says
// Not saved on sample data and a reload shows the draft unchanged. Screenshots go to evidenceDir('987', 'uc').
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { asRole, check, chromium, consoleSignIn, evidenceDir, finish, PLATFORM_PORT, withUiStack } from '@ops-ai/usecase-runner/harness';

const VIEWER = 'r.menon@harborpine.example';
const ADMIN = 'p.shah@harborpine.example';
const REVIEWER = 'm.okafor@harborpine.example';
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('987', 'uc');
const PLATFORM = `http://127.0.0.1:${PLATFORM_PORT}`;
const NO_EVIDENCE = { assessment: 'asm_atlas_cra', risk: 'r4' };
process.env.OPS_FLAGS = JSON.stringify(['risk_area']);

async function step(name, body, page) {
  try {
    await body();
  } catch (e) {
    await page?.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => {});
    check(name, false, `${String(e).slice(0, 300)} at ${page?.url() ?? 'no page'}`);
  }
}

await withUiStack(
  async (consoleUrl) => {
    mkdirSync(SHOTS, { recursive: true });
    const errors = [];
    const browser = await chromium.launch();
    try {
      const page = await consoleSignIn(browser, consoleUrl, VIEWER, PASSWORD, errors);
      const sideways = [];
      const visited = [];
      const shot = async (name) => {
        for (const [w, scheme] of [[1440, 'light'], [1440, 'dark'], [390, 'light'], [390, 'dark']]) {
          await page.emulateMedia({ colorScheme: scheme });
          await page.setViewportSize({ width: w, height: w === 390 ? 844 : 1000 });
          await page.waitForTimeout(600);
          await page.screenshot({ path: join(SHOTS, `${name}-${w}-${scheme}.png`), fullPage: true });
          if (w === 390 && (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth))) sideways.push(`${name} at 390`);
        }
        await page.emulateMedia({ colorScheme: 'light' });
        await page.setViewportSize({ width: 1440, height: 1000 });
        visited.push([name, page.url()]);
      };

      await step('1 the sidebar offers AI Risk and its portfolio', async () => {
        const row = page.getByRole('link', { name: 'Portfolio', exact: true });
        await row.first().waitFor({ timeout: 60_000 });
        await row.first().click();
        await page.waitForURL(/\/risk$/, { timeout: 60_000 });
        check('1 the sidebar offers AI Risk and its portfolio', true);
      }, page);

      await step('2 the portfolio shows its numbers, marked sample data', async () => {
        await page.getByTestId('risk-portfolio').waitFor({ timeout: 60_000 });
        const badge = await page.getByTestId('risk-sample-badge').isVisible();
        const rows = await page.getByTestId('risk-projects').getByRole('row').count();
        check('2 the portfolio shows its numbers, marked sample data', badge && rows > 1, { badge, rows });
        await shot('portfolio');
      }, page);

      await step('3 a project opens its hub with its assessments', async () => {
        await page.getByTestId('risk-projects').getByRole('link').first().click();
        await page.waitForURL(/\/risk\/hub\//, { timeout: 60_000 });
        await page.getByTestId('risk-hub').waitFor({ timeout: 60_000 });
        const assessments = await page.getByTestId('risk-assessments').getByRole('link').count();
        check('3 a project opens its hub with its assessments', assessments > 0, { assessments, url: page.url() });
        await shot('hub');
      }, page);

      await step('4 an assessment opens its draft, and a citation reaches its passage', async () => {
        await page.getByTestId('risk-assessments').getByRole('link').first().click();
        await page.waitForURL(/\/risk\/assessments\/.+\/draft/, { timeout: 60_000 });
        await page.getByTestId('risk-draft').waitFor({ timeout: 60_000 });
        const citation = page.getByTestId('risk-draft-risks').getByRole('link').first();
        const target = (await citation.getAttribute('href'))?.slice(1) ?? '';
        await citation.click();
        const shown = await page.locator(`[id="${target}"]`).isVisible();
        check('4 an assessment opens its draft, and a citation reaches its passage', Boolean(target) && shown, { target, shown });
        await shot('draft');
      }, page);

      // Failure mode: a person who only reads can act on a draft.
      await step('5 a viewer sees Accept, Rewrite and Ask locked', async () => {
        const locked = {
          accept: await page.getByTestId('locked-risk-decide').first().isVisible(),
          rewrite: await page.getByTestId('locked-risk-edit').first().isVisible(),
          ask: await page.getByTestId('locked-risk-run').first().isVisible(),
        };
        check('5 a viewer sees Accept, Rewrite and Ask locked', locked.accept && locked.rewrite && locked.ask, locked);
      }, page);

      const admin = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
      const fits = async (name) => {
        await admin.setViewportSize({ width: 390, height: 844 });
        await admin.waitForTimeout(600);
        await admin.screenshot({ path: join(SHOTS, `admin-${name}-390-light.png`), fullPage: true });
        if (await admin.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)) sideways.push(`admin ${name} at 390`);
        await admin.setViewportSize({ width: 1440, height: 1000 });
        await admin.screenshot({ path: join(SHOTS, `admin-${name}-1440-light.png`), fullPage: true });
      };
      await step('6 an admin reads the same pages', async () => {
        const seen = [];
        for (const [name, url] of visited) {
          await admin.goto(url, { waitUntil: 'domcontentloaded', timeout: 60_000 });
          await admin.getByTestId(`risk-${name}`).waitFor({ timeout: 60_000 });
          for (const w of [1440, 390]) {
            await admin.setViewportSize({ width: w, height: w === 390 ? 844 : 1000 });
            await admin.waitForTimeout(600);
            await admin.screenshot({ path: join(SHOTS, `admin-${name}-${w}-light.png`), fullPage: true });
            if (w === 390 && (await admin.evaluate(() => document.documentElement.scrollWidth > window.innerWidth))) sideways.push(`admin ${name} at 390`);
          }
          seen.push(name);
        }
        check('6 an admin reads the same pages', seen.length === 3, seen);
      }, admin);

      // Failure mode: the heat map ignores the metric it is asked to count.
      await step('7 the overview shows a 5x5 heat map that follows its metric', async () => {
        await admin.setViewportSize({ width: 1440, height: 1000 });
        // The workspace has its own Overview row, so the link is found by its address.
        await admin.locator('a[href="/risk/overview"]').first().click();
        await admin.waitForURL(/\/risk\/overview$/, { timeout: 60_000 });
        await admin.getByTestId('risk-heat-map').waitFor({ timeout: 60_000 });
        const cells = await admin.locator('[data-testid^="risk-heat-"][role="cell"]').count();
        const before = await admin.getByTestId('risk-heat-3-3').innerText();
        await admin.getByTestId('risk-metric-above_appetite').click();
        await admin.getByTestId('risk-heat-3-3').filter({ hasNotText: new RegExp(`^${before}$`) }).waitFor({ timeout: 30_000 });
        const after = await admin.getByTestId('risk-heat-3-3').innerText();
        check('7 the overview shows a 5x5 heat map that follows its metric', cells === 25 && before !== after, { cells, before, after });
        await fits('overview');
      }, admin);

      // Failure mode: an answer cites a passage it does not list.
      await step('8 the hub answers a question with its cited passages', async () => {
        const hub = visited.find(([name]) => name === 'hub')?.[1] ?? '';
        await admin.goto(hub, { waitUntil: 'domcontentloaded', timeout: 60_000 });
        await admin.getByTestId('risk-hub-ask-input').fill('Does a vendor that changes its model provider need a re-test?');
        await admin.getByTestId('risk-hub-ask-submit').click();
        const answer = admin.getByTestId('risk-hub-ask-answer');
        await answer.waitFor({ timeout: 60_000 });
        const text = await answer.locator('p').first().innerText();
        const cited = [...text.matchAll(/\[(\d+)\]/g)].map((m) => m[1]);
        const listed = await admin.getByTestId('risk-hub-ask-answer-citations').locator('li').allInnerTexts();
        const numbers = listed.map((l) => l.trim().split(/\s/)[0]);
        check('8 the hub answers a question with its cited passages', cited.length > 0 && cited.every((n) => numbers.includes(n)), { cited, numbers });
        await fits('hub-answer');
      }, admin);

      // Failure mode: a write on sample data is kept, so the draft reads differently after a reload.
      await step('9 the draft accepts, rewrites, regenerates and asks, and keeps nothing', async () => {
        const draft = visited.find(([name]) => name === 'draft')?.[1] ?? '';
        await admin.goto(draft, { waitUntil: 'domcontentloaded', timeout: 60_000 });
        await admin.getByTestId('risk-draft').waitFor({ timeout: 60_000 });
        const first = admin.getByTestId('risk-draft-risks').locator('li[data-testid^="risk-draft-risk-"]').first();
        const id = ((await first.getAttribute('data-testid')) ?? '').replace('risk-draft-risk-', '');
        const original = await first.locator('p').first().innerText();
        await admin.getByTestId(`risk-accept-${id}`).click();
        await admin.getByTestId(`risk-accepted-${id}`).waitFor({ timeout: 30_000 });
        await admin.getByTestId(`risk-rewrite-${id}`).click();
        await admin.getByTestId('risk-rewrite-instruction').fill('Name the vendor and the notice period');
        await admin.getByTestId('risk-rewrite-submit').click();
        await admin.getByTestId('risk-rewrite-instruction').waitFor({ state: 'detached', timeout: 30_000 });
        const rewritten = await first.locator('p').first().innerText();
        await admin.getByTestId(`risk-regenerate-${id}`).click();
        await admin.waitForFunction((t) => !document.querySelector(`[data-testid="${t}"]`)?.hasAttribute('disabled'), `risk-regenerate-${id}`, { timeout: 30_000 });
        await admin.getByTestId(`risk-not-saved-${id}`).waitFor({ timeout: 30_000 });
        await admin.getByTestId('risk-draft-ask-input').fill('Which sources say the vendor can change its model?');
        await admin.getByTestId('risk-draft-ask-submit').click();
        await admin.getByTestId('risk-draft-ask-answer').waitFor({ timeout: 60_000 });
        await fits('draft-actions');
        await admin.reload({ waitUntil: 'domcontentloaded' });
        await admin.getByTestId('risk-draft').waitFor({ timeout: 60_000 });
        const reloaded = await admin.getByTestId(`risk-draft-risk-${id}`).locator('p').first().innerText();
        const stillAccepted = await admin.getByTestId(`risk-accepted-${id}`).count();
        check('9 the draft accepts, rewrites, regenerates and asks, and keeps nothing', rewritten !== original && reloaded === original && stillAccepted === 0, { id, rewritten, reloaded, original, stillAccepted });
      }, admin);

      // Failure mode: a risk with no evidence is accepted. It offers Send question instead, which fills the box.
      await step('10 a risk with no evidence offers Send question, not Accept', async () => {
        await admin.goto(`${consoleUrl}/risk/assessments/${NO_EVIDENCE.assessment}/draft`, { waitUntil: 'domcontentloaded', timeout: 60_000 });
        await admin.getByTestId(`risk-draft-risk-${NO_EVIDENCE.risk}`).waitFor({ timeout: 60_000 });
        const accept = await admin.getByTestId(`risk-accept-${NO_EVIDENCE.risk}`).count();
        await admin.getByTestId(`risk-send-question-${NO_EVIDENCE.risk}`).click();
        const asked = await admin.getByTestId('risk-draft-ask-input').inputValue();
        check('10 a risk with no evidence offers Send question, not Accept', accept === 0 && asked.startsWith('Is there evidence'), { accept, asked });
        await fits('draft-no-evidence');
      }, admin);

      // Failure mode: a script with an API key writes to the risk area. Both key forms are refused, naming a person's sign-in.
      await step('11 an API key is refused on a risk write', async () => {
        const url = `${PLATFORM}/v1/risk/assessments/${NO_EVIDENCE.assessment}/risks/r1/decision`;
        const seen = [];
        for (const auth of [{ 'X-Api-Key': 'ok_uc987.notasecret' }, { Authorization: 'Bearer ok_uc987.notasecret' }]) {
          const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', ...auth }, body: JSON.stringify({ decision: 'accept' }) });
          seen.push([r.status, (await r.json()).error?.code]);
        }
        check('11 an API key is refused on a risk write', seen.every(([s, c]) => s === 401 && c === 'person_required'), seen);
      }, admin);

      // Failure mode: a person reads a project while acting in a team they are not in.
      await step("12 another team's project is refused", async () => {
        const hub = new URL(visited.find(([name]) => name === 'hub')?.[1] ?? 'http://x/').pathname.split('/').pop();
        const headers = { ...(await asRole('admin')), 'X-Team-Id': 'team_not_a_member' };
        const r = await fetch(`${PLATFORM}/v1/risk/projects/${hub}/hub`, { headers });
        const code = (await r.json()).error?.code;
        check("12 another team's project is refused", r.status === 403 && code === 'team_forbidden', { hub, status: r.status, code });
      }, admin);

      // Failure mode: a Reviewer (view, run and decide, no edit) is offered Rewrite, or the service lets the rewrite through.
      await step('13 a reviewer asks and accepts, and cannot rewrite or regenerate', async () => {
        const reviewer = await consoleSignIn(browser, consoleUrl, REVIEWER, PASSWORD, errors);
        await reviewer.goto(`${consoleUrl}/risk/assessments/${NO_EVIDENCE.assessment}/draft`, { waitUntil: 'domcontentloaded', timeout: 60_000 });
        await reviewer.getByTestId('risk-draft-risk-r1').waitFor({ timeout: 60_000 });
        const editLocked = await reviewer.getByTestId('locked-risk-edit').first().isVisible();
        const rewriteOffered = await reviewer.getByTestId('risk-rewrite-r1').count();
        await reviewer.getByTestId('risk-accept-r1').click();
        await reviewer.getByTestId('risk-accepted-r1').waitFor({ timeout: 30_000 });
        await reviewer.getByTestId('risk-draft-ask-input').fill('Which sources say the vendor can change its model?');
        await reviewer.getByTestId('risk-draft-ask-submit').click();
        await reviewer.getByTestId('risk-draft-ask-answer').waitFor({ timeout: 60_000 });
        const headers = await asRole('approver');
        const refused = {};
        for (const [route, body] of [['rewrite', { instruction: 'Name the vendor' }], ['regenerate', undefined]]) {
          const r = await fetch(`${PLATFORM}/v1/risk/assessments/${NO_EVIDENCE.assessment}/risks/r1/${route}`, {
            method: 'POST',
            headers,
            ...(body ? { body: JSON.stringify(body) } : {}),
          });
          refused[route] = [r.status, (await r.json()).error?.code];
        }
        const both = Object.values(refused).every(([status, code]) => status === 403 && code === 'role_required');
        check('13 a reviewer asks and accepts, and cannot rewrite or regenerate', editLocked && rewriteOffered === 0 && both, { editLocked, rewriteOffered, refused });
        await reviewer.context().close();
      }, admin);

      check('14 no page scrolls sideways at 390', sideways.length === 0, sideways);
      check('14 no page error', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, platformEnv: { OPS_FLAGS: JSON.stringify(['risk_area']) } },
);
finish();
