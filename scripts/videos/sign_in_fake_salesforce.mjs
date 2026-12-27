// Signs one person in to the fake Salesforce that `make demo-salesforce` keeps running, on the team's Salesforce app page:
//   node scripts/videos/sign_in_fake_salesforce.mjs <email> <team id>
// The fake's sign-in host exists only for a browser that routes it to the fake, as scripts/demo-salesforce/walk.mjs does.
// Not run against a stack in this repository's own tests: it needs the fake, which only that make target starts.
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

process.env.OPS_USECASE_PLATFORM_PORT ??= process.env.OPS_PLATFORM_PORT ?? '8710';
const { ROOT, chromium } = await import('@ops-ai/usecase-runner/harness');

const [email, team] = process.argv.slice(2);
if (!email || !team) {
  console.error('usage: node sign_in_fake_salesforce.mjs <email> <team id>');
  process.exit(2);
}
const run = process.env.OPS_RUN_DIR ?? join(ROOT, '.run');
const infoFile = join(run, 'fake-salesforce/info.json');
if (!existsSync(infoFile)) {
  console.log(`FAIL no fake Salesforce at ${infoFile}; start it with make demo-salesforce`);
  process.exit(1);
}
const fake = JSON.parse(readFileSync(infoFile, 'utf8').split('\n')[0]);
const LOGIN = 'login.salesforce.test';
const origin = (process.env.OPS_VIDEO_ORIGIN ?? `http://localhost:${process.env.OPS_CONSOLE_PORT ?? 3016}`).replace(/\/$/, '');
const password = process.env.OPS_PLATFORM_DEMO_PASSWORD || 'northfield-demo';

const browser = await chromium.launch();
try {
  const context = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  await context.addInitScript((t) => sessionStorage.setItem('ops-team', t), team);
  const [address, port] = JSON.parse(fake.settings.OPS_EGRESS_RESOLVE)[LOGIN].split(':');
  await context.route(`https://${LOGIN}/**`, async (route) => {
    const u = new URL(route.request().url());
    const response = await route.fetch({ url: `https://${address}:${port}${u.pathname}${u.search}`, headers: { ...route.request().headers(), host: LOGIN }, maxRedirects: 0, ignoreHTTPSErrors: true });
    await route.fulfill({ response });
  });
  const page = await context.newPage();
  await page.goto(`${origin}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Work email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  await page.goto(`${origin}/integrations/apps/${encodeURIComponent('plugin:opsai.salesforce')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const [popup] = await Promise.all([page.waitForEvent('popup', { timeout: 60_000 }), page.getByTestId('connection-connect').first().click()]);
  const name = popup.locator('input[name=username]');
  await name.waitFor({ timeout: 60_000 });
  await name.fill(email.split('@')[0]);
  await popup.locator('input[type=submit], button[type=submit]').first().click();
  const closed = await popup.waitForEvent('close', { timeout: 60_000 }).then(() => true, () => false);
  console.log(closed ? `signed ${email} in to the fake Salesforce` : 'FAIL the sign-in pop-up did not close');
  process.exitCode = closed ? 0 : 1;
} finally {
  await browser.close();
}
