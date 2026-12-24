// uc-1001 a risk admin assesses a project, ui layer: docs/usecases/platform-service/a-risk-admin-assesses-a-project.md.
// A stack on saved risk data (OPS_RISK_SOURCE=stored). Priya, an admin, adds a project, opens its Assessment tab,
// cannot save until every question is answered, saves five answers and reads Critical with both reviews waiting, then
// sets the level to High with a reason. The run deletes the project it made. Screenshots go to evidenceDir('1001', 'uc').
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const ADMIN = 'p.shah@harborpine.example';
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('1001', 'uc');
const REASON = 'The pilot runs in one region with a person reading every flagged claim.';
const ANSWERS = { decides: 'person', personalData: 'yes', actsOnOutput: 'unchecked', vendorModel: 'yes' };

async function step(name, body, page) {
  try {
    await body();
  } catch (e) {
    await page?.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => {});
    check(name, false, `${String(e).slice(0, 300)} at ${page?.url() ?? 'no page'}`);
  }
}

// OPS_LANE_CONSOLE_URL: a lane's own running stack, used as it is; else the harness starts one.
const lane = process.env.OPS_LANE_CONSOLE_URL?.replace(/\/+$/, '');
const run = lane ? (body) => body(lane) : (body) => withUiStack(body, { platform: true, platformEnv: { OPS_FLAGS: JSON.stringify(['risk_area']), OPS_RISK_SOURCE: 'stored' } });

await run(
  async (consoleUrl) => {
    mkdirSync(SHOTS, { recursive: true });
    const errors = [];
    const browser = await chromium.launch();
    let hub = null;
    const named = `Claims triage ${Math.random().toString(36).slice(2, 6)}`;
    try {
      const page = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
      const tab = () => page.getByTestId('risk-assessment-questions');

      await step('1 a new project opens on questions, and Save waits for every answer', async () => {
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        await page.locator('#risk-project-name').fill(named);
        await page.getByRole('radio', { name: /Something else/ }).click();
        await page.getByTestId('risk-project-create').click();
        await page.waitForURL(/\/risk\/hub\/rp_/, { timeout: 60_000 });
        hub = page.url().split('?')[0];
        await page.goto(`${hub}?tab=assessment`, { waitUntil: 'domcontentloaded' });
        await tab().waitFor({ timeout: 60_000 });
        for (const [key, value] of Object.entries(ANSWERS)) await page.getByTestId(`risk-answer-${key}-${value}`).click();
        const held = await page.getByTestId('risk-assessment-save').isDisabled();
        const told = await page.getByTestId('risk-assessment-missing').isVisible();
        check('1 a new project opens on questions, and Save waits for every answer', held && told, { held, told });
      }, page);

      await step('2 five answers save as Critical with a privacy and a vendor review waiting', async () => {
        await page.getByTestId('risk-answer-reach-up_to_10000').click();
        await page.getByTestId('risk-assessment-save').click();
        const result = page.getByTestId('risk-assessment-result');
        await result.waitFor({ timeout: 60_000 });
        const level = (await page.getByTestId('risk-assessment-level').innerText()).trim();
        const reviews = await page.getByTestId('risk-reviews').innerText();
        const ok = /critical/i.test(level) && reviews.includes('Privacy review') && reviews.includes('Vendor review') && (reviews.match(/Waiting/g) ?? []).length === 2;
        await page.screenshot({ path: join(SHOTS, 'assessed-1440.png'), fullPage: true });
        check('2 five answers save as Critical with a privacy and a vendor review waiting', ok, { level, reviews });
      }, page);

      await step('2b the Portfolio summary counts the critical project', async () => {
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        const portfolio = page.getByTestId('risk-portfolio');
        await portfolio.waitFor({ timeout: 60_000 });
        // The critical count is the footer of the High or critical tile: "of N projects, X critical".
        const tile = portfolio.getByText('High or critical', { exact: true }).first();
        const shown = await tile.waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const card = shown ? await tile.locator('xpath=../..').innerText() : '';
        const found = card.match(/High or critical\s+([\d,]+)\s+of [\d,]+ projects?, ([\d,]+) critical/);
        const [both, critical] = [found?.[1], found?.[2]].map((n) => Number((n ?? '0').replaceAll(',', '')));
        await page.screenshot({ path: join(SHOTS, 'portfolio-critical-1440.png') });
        check('2b the Portfolio summary counts the critical project', critical >= 1 && both >= critical, { shown, card });
      }, page);

      await step('2c the Risk level filter offers Critical and keeps the critical project', async () => {
        await page.getByTestId('risk-projects').locator('[data-slot="popover-trigger"]', { hasText: 'Risk level' }).click();
        const option = page.getByRole('option', { name: 'Critical' });
        const offered = await option.waitFor({ timeout: 10_000 }).then(() => true, () => false);
        if (offered) {
          await option.click();
          // The filter popover applies its draft only on Apply; the table settles on the filtered request.
          const filtered = page.waitForResponse((r) => /\/v1\/risk\/inventory\?/.test(r.url()) && r.url().includes('riskLevel=critical'), { timeout: 30_000 }).catch(() => null);
          await page.getByTestId('facet-apply').click();
          await filtered;
          await page.waitForLoadState('networkidle').catch(() => {});
        }
        const kept = offered && (await page.getByTestId('risk-projects').getByText(named).isVisible());
        check('2c the Risk level filter offers Critical and keeps the critical project', kept, { offered, kept });
      }, page);

      await step('3 the admin sets the level to High only with a reason, and the reason shows', async () => {
        await page.goto(`${hub}?tab=assessment`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-assessment-result').waitFor({ timeout: 60_000 });
        await page.getByTestId('risk-level-set-open').click();
        await page.getByTestId('risk-level-high').click();
        const held = await page.getByTestId('risk-level-set-save').isDisabled();
        await page.getByTestId('risk-level-reason-input').fill(REASON);
        await page.getByTestId('risk-level-set-save').click();
        await page.getByTestId('risk-level-reason').waitFor({ timeout: 60_000 });
        const level = (await page.getByTestId('risk-assessment-level').innerText()).trim();
        const reason = await page.getByTestId('risk-level-reason').innerText();
        const summary = await page.getByTestId('risk-assessment-summary').innerText();
        check('3 the admin sets the level to High only with a reason, and the reason shows', held && /high/i.test(level) && reason.includes(REASON) && summary.includes('Set by hand'), { held, level, reason, summary });
      }, page);

      await step('4 the tab reads at 390 wide with no sideways scroll', async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-assessment-result').waitFor({ timeout: 60_000 });
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        await page.screenshot({ path: join(SHOTS, 'assessed-390.png'), fullPage: true });
        check('4 the tab reads at 390 wide with no sideways scroll', wide <= 0, { wide });
        await page.setViewportSize({ width: 1440, height: 900 });
      }, page);

      await step('the project this run made is deleted', async () => {
        await page.goto(hub, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-project-delete').click({ timeout: 60_000 });
        await page.getByTestId('delete-risk-project-confirm-btn').click();
        const back = await page.waitForURL((u) => u.pathname === '/risk', { timeout: 60_000 }).then(() => true, () => false);
        check('the project this run made is deleted', back, page.url());
      }, page);

      check('no console errors on the way', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
);

finish();
