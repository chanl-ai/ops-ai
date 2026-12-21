// uc-991 the second line reads the risk portfolio, a project hub and a draft, ui layer:
// docs/usecases/platform-service/the-second-line-reads-the-risk.md. The stack with risk_area on. Priya, an admin who holds
// access.manage, finds AI Risk in the sidebar, reads the portfolio marked Sample data, opens the highest-risk project's hub
// from the projects table, then one assessment's draft, and follows a citation to its passage. Each page is shot at 1440
// and 390 wide, light and dark, and must not scroll sideways at 390. Ravi, a viewer, and James, a builder, neither of whom
// holds access.manage, are then offered no AI Risk row and open the same three addresses: each says the page could not be
// found, as with the flag off, and shows none of the Risk content. Screenshots go to evidenceDir('991', 'uc').
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const ADMIN = 'p.shah@harborpine.example';
const WITHOUT_ACCESS = [
  ['Ravi', 'r.menon@harborpine.example'],
  ['James', 'j.richardson@harborpine.example'],
];
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('991', 'uc');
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
      const page = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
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

      await step('5 a viewer and a member are offered no Risk row, and each page says they lack access', async () => {
        const told = [];
        for (const [who, email] of WITHOUT_ACCESS) {
          const other = await consoleSignIn(browser, consoleUrl, email, PASSWORD, errors);
          // The sidebar fills in once the person's cells load, so an absent row only means something after that.
          await other.locator('[data-sidebar="content"] a[href]').first().waitFor({ timeout: 60_000 });
          await other.getByTestId('sidebar-cells-loading').waitFor({ state: 'hidden', timeout: 60_000 });
          const offered = await other.locator('a[href="/risk"]').count();
          const pages = [];
          for (const [name, url] of visited) {
            await other.goto(url, { waitUntil: 'domcontentloaded', timeout: 60_000 });
            const refusedHere = await other.getByTestId('query-forbidden').first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
            const content = await other.getByTestId(`risk-${name}`).count();
            // A sample install makes no risk base, so the refusal points nowhere: read once its Knowledge check settles.
            await other.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => {});
            const pointer = await other.getByText('The risk documents are readable in Knowledge.').count();
            if (who === 'Ravi') {
              for (const w of [1440, 390]) {
                await other.setViewportSize({ width: w, height: w === 390 ? 844 : 1000 });
                await other.waitForTimeout(600);
                await other.screenshot({ path: join(SHOTS, `ravi-${name}-${w}-light.png`), fullPage: true });
                if (w === 390 && (await other.evaluate(() => document.documentElement.scrollWidth > window.innerWidth))) sideways.push(`Ravi ${name} at 390`);
              }
            }
            pages.push({ name, refusedHere, content, pointer });
          }
          told.push({ who, offered, pages });
        }
        const refused = visited.length === 3 && told.every((t) => t.offered === 0 && t.pages.every((p) => p.refusedHere && p.content === 0 && p.pointer === 0));
        check('5 a viewer and a member are offered no Risk row, and each page says they lack access', refused, told);
      }, page);

      check('6 no page scrolls sideways at 390', sideways.length === 0, sideways);
      check('6 no page error', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, platformEnv: { OPS_FLAGS: JSON.stringify(['risk_area']), OPS_RISK_SOURCE: 'sample' } },
);
finish();
