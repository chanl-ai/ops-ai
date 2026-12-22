// The project page's Edit project and Request sign-off, ui layer, by failure mode: a rename that does not save; the
// Request sign-off button pressable while a sign-off waits, or without saying why it is not; a send that goes out with
// no confirmation; a refusal that never reaches the person, or a dialog that closes on it; two presses that open two
// reviews. A stack on saved risk data (OPS_RISK_SOURCE=stored), signed in as Priya, an admin, who makes the project and
// its assessment through the public routes first. The send route is slowed or refused in the browser only, so each
// case is certain. Not covered here: the owner field hidden from a risk manager without team.manage, which needs such a
// person in the seed.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';

const ADMIN = 'p.shah@harborpine.example';
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('1000', 'edit-ui');
const id = (prefix, n) => `${prefix}_${Array.from({ length: n }, () => 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)]).join('')}`;
const LOWEST = { decides: 'internal', personalData: 'no', actsOnOutput: 'advice', vendorModel: 'no', reach: 'under_100' };
const SIGN_OFF = '**/v1/risk/projects/*/sign-off';

async function seed() {
  const priya = uiTarget('admin', { email: ADMIN, password: PASSWORD });
  const send = async (path, body) => {
    const res = await fetch(`${priya.platform}${path}`, { method: 'POST', headers: await priya.headers(), body: JSON.stringify(body) });
    const text = await res.text();
    if (res.status !== 200 && res.status !== 201) throw new Error(`setup: POST ${path} answered ${res.status}: ${text.slice(0, 300)}`);
    return JSON.parse(text).data;
  };
  const project = await send('/v1/risk/projects', { id: id('rp', 12), name: 'Edit and send model', kind: 'model', usesAi: true });
  await send(`/v1/risk/projects/${project.id}/assessments`, { id: id('ra', 12), answers: LOWEST });
  return project;
}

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
    const project = await seed();
    const browser = await chromium.launch();
    try {
      const page = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, []);
      const open = async () => {
        await page.goto(`${consoleUrl}/risk/hub/${project.id}`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-hub').waitFor({ timeout: 60_000 });
      };
      const button = page.getByTestId('risk-send-sign-off');

      await step('1 Edit project renames the project and the page shows the new name', async () => {
        await open();
        await page.getByTestId('risk-edit-project-open').click();
        await page.getByTestId('risk-edit-project').waitFor({ timeout: 30_000 });
        await page.getByLabel('Name').fill('Edit and send model v2');
        await page.getByTestId('risk-project-save').click();
        await page.getByRole('heading', { name: 'Edit and send model v2' }).waitFor({ timeout: 30_000 });
        check('1 Edit project renames the project and the page shows the new name', true, {});
      }, page);

      await step('2 Request sign-off asks first, shows a refusal in the dialog, and two presses send one review', async () => {
        await open();
        const sent = [];
        let refuse = true;
        await page.route(SIGN_OFF, async (route) => {
          sent.push(route.request().postDataJSON().id);
          if (refuse) {
            return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'sign_off_waiting', message: 'A sign-off is already waiting for this project.' } }) });
          }
          await new Promise((r) => setTimeout(r, 1500));
          return route.continue();
        });
        await button.click();
        const sentBeforeConfirm = sent.length;
        const confirm = page.getByTestId('risk-send-sign-off-confirm');
        await confirm.waitFor({ timeout: 10_000 });
        await confirm.click();
        const refusal = await page.getByTestId('risk-send-sign-off-error').innerText({ timeout: 10_000 });
        const stillOpen = await confirm.isVisible();
        refuse = false;
        await confirm.dblclick();
        await page.getByText('Sent Edit and send model v2 for sign-off').waitFor({ timeout: 30_000 }).catch(() => {});
        await page.unroute(SIGN_OFF);
        const accepted = sent.slice(1);
        check(
          '2 Request sign-off asks first, shows a refusal in the dialog, and two presses send one review',
          sentBeforeConfirm === 0 && refusal.includes('already waiting') && stillOpen && accepted.length === 1 && new Set(sent).size === 2,
          { sentBeforeConfirm, refusal, stillOpen, sent },
        );
      }, page);

      await step('3 the button is disabled with its reason while a sign-off waits', async () => {
        await open();
        const disabled = await button.isDisabled();
        await button.locator('xpath=..').hover();
        const reason = await page.getByRole('tooltip').innerText({ timeout: 10_000 }).catch(() => '');
        check('3 the button is disabled with its reason while a sign-off waits', disabled && reason.includes('already waiting'), { disabled, reason });
        await page.screenshot({ path: join(SHOTS, 'sign-off-waiting-1440.png') });
      }, page);
    } finally {
      await browser.close();
    }
  },
  { platform: true, platformEnv: { OPS_FLAGS: JSON.stringify(['risk_area']), OPS_RISK_SOURCE: 'stored' } },
);
finish();
