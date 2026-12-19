// uc-1005 a risk admin downloads a project's evidence file, ui layer:
// docs/usecases/platform-service/a-risk-admin-downloads-evidence.md. A stack on saved risk data (OPS_RISK_SOURCE=stored).
// Priya, an admin, adds a project, presses Download evidence on its page, gets a JSON file named for the project and
// a toast with its counts, and the button fits at 390 wide. The run deletes the project it made. Screenshots go to
// evidenceDir('1003', 'uc').
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const ADMIN = 'p.shah@harborpine.example';
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('1003', 'uc');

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
    let pid = null;
    const named = `Evidence model ${Math.random().toString(36).slice(2, 6)}`;
    try {
      const page = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);

      await step('1 a new project page offers Download evidence to the admin', async () => {
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        await page.locator('#risk-project-name').fill(named);
        await page.getByRole('radio', { name: /Something else/ }).click();
        await page.getByTestId('risk-project-create').click();
        await page.waitForURL(/\/risk\/hub\/rp_/, { timeout: 60_000 });
        hub = page.url().split('?')[0];
        pid = hub.split('/').pop();
        const shown = await page.getByTestId('risk-download-evidence').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        check('1 a new project page offers Download evidence to the admin', shown, page.url());
      }, page);

      await step('2 Download evidence saves <project>-evidence-<date>.json holding the project', async () => {
        const [download] = await Promise.all([page.waitForEvent('download', { timeout: 60_000 }), page.getByTestId('risk-download-evidence').click()]);
        const name = download.suggestedFilename();
        const file = join(SHOTS, name);
        await download.saveAs(file);
        const body = JSON.parse(readFileSync(file, 'utf8'));
        const ok = new RegExp(`^${pid}-evidence-\\d{4}-\\d{2}-\\d{2}\\.json$`).test(name) && body.project?.project?.id === pid && Array.isArray(body.auditEntries);
        check('2 Download evidence saves <project>-evidence-<date>.json holding the project', ok, { name, counts: body.counts });
      }, page);

      await step('3 a toast names the file and how many audit entries it holds', async () => {
        const toast = page.locator('[data-sonner-toast]').filter({ hasText: 'Downloaded' });
        await toast.waitFor({ timeout: 30_000 });
        const text = await toast.innerText();
        await page.screenshot({ path: join(SHOTS, 'downloaded-1440.png') });
        check('3 a toast names the file and how many audit entries it holds', text.includes(`${pid}-evidence-`) && /audit entr/.test(text), text);
      }, page);

      await step('4 the page header fits at 390 wide with the download button in it', async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.reload({ waitUntil: 'domcontentloaded' });
        const button = page.getByTestId('risk-download-evidence');
        await button.waitFor({ timeout: 60_000 });
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        const box = await button.boundingBox();
        await page.screenshot({ path: join(SHOTS, 'hub-390.png') });
        check('4 the page header fits at 390 wide with the download button in it', wide <= 0 && box && box.x + box.width <= 390, { wide, box });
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
