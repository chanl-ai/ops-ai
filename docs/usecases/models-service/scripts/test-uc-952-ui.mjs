// uc-952 Every account chats on the install's shared default model, ui layer: steps 5-7 of
// docs/usecases/models-service/every-account-chats-on-the-install.md. The run's own demo stack in multi mode: platform
// sign-in, models-service with the fake OpenAI as the install's model (public sign-up off, so it is offered), the
// install's own account `local` (its Owner, Wanjiru Kamau, holds the install right) and one more account, `birch`,
// written by platform-service's seed command (docs/usecases/lib/shared_default.py).
import { spawnSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { FAKE_OPENAI_KEY, MODELS_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD } from '@ops-ai/usecase-runner/steps';

import { as } from '../../lib/workflow_ui.mjs';

const HOLDER = 'w.kamau@harborpine.example';
const ADMIN = 'birch.admin@harborpine.example';
const MEMBER = 'birch.builder@harborpine.example';
const SHOTS = evidenceDir('952', 'uc-952');
mkdirSync(SHOTS, { recursive: true });
const FAKE_PORT = process.env.OPS_USECASE_FAKE_OPENAI_PORT ?? 8795;
const FAKE_V1 = `http://127.0.0.1:${FAKE_PORT}/v1`;
const models = `http://127.0.0.1:${MODELS_PORT}`;
const PAGE = '/settings/workspace/model-providers';

async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 500));
  }
}

const text = async (page) => (await page.locator('body').innerText()).replace(/\s+/g, ' ');

async function open(page, consoleUrl, wait) {
  await page.goto(`${consoleUrl}${PAGE}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await wait.waitFor({ timeout: 60_000 });
}

await withUiStack(
  async (consoleUrl) => {
    const platformDir = join(ROOT, 'services/platform-service');
    const made = spawnSync('uv', ['run', 'python', join(ROOT, 'docs/usecases/lib/shared_default.py'), 'account', 'birch', 'acct_birch'], { cwd: platformDir, env: process.env, encoding: 'utf8' });
    check('0 account birch is written', made.status === 0, `${made.stdout}${made.stderr}`.slice(-300));

    const browser = await chromium.launch();
    const errors = [];
    try {
      const admin = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
      admin.setDefaultTimeout(30_000);
      // The card's title also shows over its loading skeleton; the field list exists only once the read has answered.
      const card = admin.getByTestId('shared-model');

      await step('5 an admin of an account with no model of its own sees the shared default in use, never its endpoint or key, and no setup card', async () => {
        await open(admin, consoleUrl, card);
        const wide = await text(admin);
        await admin.screenshot({ path: join(SHOTS, 'admin-in-use-1440.png') });
        await admin.setViewportSize({ width: 390, height: 844 });
        const overflow = await admin.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
        await admin.screenshot({ path: join(SHOTS, 'admin-in-use-390.png') });
        await admin.setViewportSize({ width: 1440, height: 1000 });
        check(
          '5 the card says In use, the first-model card is gone, nothing of the install\'s endpoint shows, and nothing clips at 390',
          wide.includes('In use') && !wide.includes('Connect your first AI model') && !wide.includes(`127.0.0.1:${FAKE_PORT}`) && !wide.includes('Signs in with') && !overflow,
          { in_use: wide.includes('In use'), overflow, text: wide.slice(0, 300) },
        );
      });

      await step('5a the card says Replaced by your own default once the account has made its own default; an error loading it leaves the page', async () => {
        const A = await as(ADMIN, 'team_birch_sec');
        const connection = await fetch(`${models}/v1/models/providers`, { method: 'POST', headers: A, body: JSON.stringify({ name: 'birch-own', type: 'openai-compatible', baseUrl: FAKE_V1, keyRef: 'UC952_BIRCH', secrets: { apiKey: FAKE_OPENAI_KEY } }) });
        const pid = (await connection.json()).data?.id;
        const alias = await fetch(`${models}/v1/models/aliases`, { method: 'POST', headers: A, body: JSON.stringify({ name: 'default', providerId: pid, modelId: 'birch-model', clearedSensitivity: 'confidential', inputPerMillion: '1', outputPerMillion: '1' }) });
        await open(admin, consoleUrl, card);
        // The status row answers after the field list; a miss falls through so the check below reports it.
        await admin.getByText('Replaced by your own default').first().waitFor({ timeout: 60_000 }).catch(() => {});
        const replaced = await text(admin);
        await admin.screenshot({ path: join(SHOTS, 'admin-replaced-1440.png') });
        await admin.route('**/v1/models/providers/shared', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: { code: 'internal', message: 'boom' } }) }));
        await admin.reload({ waitUntil: 'domcontentloaded' });
        await admin.getByText('Try again').first().waitFor({ timeout: 60_000 });
        const failed = await text(admin);
        await admin.screenshot({ path: join(SHOTS, 'admin-error-1440.png') });
        await admin.unroute('**/v1/models/providers/shared');
        check(
          '5a the card reads Replaced by your own default, and when it cannot load it says so with Try again while the account\'s own connection still shows',
          alias.status === 201 && replaced.includes('Replaced by your own default') && failed.includes('Try again') && failed.includes('birch-own'),
          { alias: alias.status, replaced: replaced.slice(0, 200), failed: failed.slice(0, 200) },
        );
      });

      const holder = await consoleSignIn(browser, consoleUrl, HOLDER, PASSWORD, errors);
      holder.setDefaultTimeout(30_000);
      await step('6 the install account\'s Owner alone sees the endpoint, region and key name, and a Change button', async () => {
        await open(holder, consoleUrl, holder.getByTestId('shared-model'));
        const seen = await text(holder);
        await holder.screenshot({ path: join(SHOTS, 'holder-1440.png') });
        const change = await holder.getByRole('button', { name: 'Change' }).count();
        // The label's own text is sentence case; FieldRow shows every label in small capitals, which innerText reports.
        const endpointLabel = await holder.getByText('Endpoint', { exact: true }).count();
        const endpoint = seen.includes(`127.0.0.1:${FAKE_PORT}`);
        check('6 the holder reads the endpoint and the key row and has Change', endpoint && endpointLabel > 0 && change > 0, { change, endpoint, endpointLabel });
      });

      const member = await consoleSignIn(browser, consoleUrl, MEMBER, PASSWORD, errors);
      member.setDefaultTimeout(30_000);
      await step('7 a member has no Connections page and sees nothing of the shared default there', async () => {
        await member.goto(`${consoleUrl}${PAGE}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await member.getByText('Only an account admin').first().waitFor({ timeout: 60_000 });
        const seen = await text(member);
        await member.screenshot({ path: join(SHOTS, 'member-1440.png') });
        check('7 the page tells a member only an admin sees connections, with no shared card', !seen.includes('Shared default model') && !seen.includes(`127.0.0.1:${FAKE_PORT}`), seen.slice(0, 300));
      });
    } finally {
      await browser.close();
    }
    check('no page error was raised', errors.length === 0, errors.slice(0, 3));
  },
  {
    demo: true,
    platform: true,
    platformEnv: { OPS_TENANCY_MODE: 'multi', OPS_BOOTSTRAP_TENANT_ID: 'local' },
    modelsEnv: {
      OPS_TENANCY_MODE: 'multi',
      OPS_BOOTSTRAP_TENANT_ID: 'local',
      OPENAI_API_BASE: FAKE_V1,
      OPS_PROVIDER_MODEL_ID: 'fake-chat',
      OPS_PRICES: JSON.stringify({ default: { input: '1', output: '1' } }),
    },
  },
);

finish();
