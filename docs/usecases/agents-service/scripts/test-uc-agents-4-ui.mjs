// uc-agents-4 a person retries a chat reply that failed on a busy model, ui layer:
// docs/usecases/agents-service/a-person-retries-a-chat-reply.md. The demo stack: turns run through models-service on
// the fake provider, whose rules answer a "retry check" question with a tool search and then refuse the next call once
// as busy. James asks from the chat home, presses Retry on the failed reply and reloads. Screenshots go to
// evidenceDir('agents-4', 'uc').
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, PLATFORM_PORT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const SHOTS = evidenceDir('agents-4', 'uc');
const QUESTION = `retry check ui-${Date.now()}: which tool reads a wire limit?`;
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const seen = (locator, ms = 90_000) => locator.waitFor({ timeout: ms }).then(() => true, () => false);

await withUiStack(
  async (consoleUrl) => {
    mkdirSync(SHOTS, { recursive: true });
    const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
    const messages = async (id) => (await (await fetch(`${agents}/chat/threads/${id}`, { headers: J })).json()).data?.messages ?? [];
    const browser = await chromium.launch();
    try {
      const errors = [];
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const retry = page.getByRole('button', { name: 'Retry', exact: true });
      const asked = page.getByText(QUESTION, { exact: true });

      // James asks from the chat home; the model answers with a tool search, then is too busy to write the reply.
      await page.goto(`${consoleUrl}/chat`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const home = page.getByTestId('home-start');
      await home.getByRole('textbox', { name: 'Message' }).fill(QUESTION);
      await home.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 60_000 });
      await page.waitForURL(/\/chat\/th_/, { timeout: 90_000 }).catch(() => undefined);
      const tid = new URL(page.url()).pathname.split('/').pop();
      const offered = await seen(retry);
      const failed = (await messages(tid)).at(-1);
      await page.screenshot({ path: join(SHOTS, 'failed-1440.png') });
      check('1 the reply stops part-way on a busy model and the failed reply offers Retry', offered && Boolean(failed?.errorCode) && failed?.canRetry === true, { offered, errorCode: failed?.errorCode, canRetry: failed?.canRetry, tid });

      // James presses Retry: the reply runs again from the call that failed and finishes.
      // Retry reruns the failed call through the retry route; a resend of the question would also finish a reply.
      const viaRetry = page.waitForRequest((r) => r.method() === 'POST' && /\/messages\/[^/]+\/retry$/.test(new URL(r.url()).pathname), { timeout: 30_000 }).then(() => true, () => false);
      if (offered) await retry.click();
      const finished = offered && (await seen(page.getByRole('button', { name: 'Regenerate' })));
      const after = await messages(tid);
      const once = await asked.count();
      await page.screenshot({ path: join(SHOTS, 'retried-1440.png') });
      const routed = offered && (await viaRetry);
      check('2 Retry ends in a finished reply through the retry route, and the failed reply no longer offers Retry', finished && routed && (await retry.count()) === 0 && after.at(-1)?.errorCode == null && after.at(-1)?.id !== failed?.id, { finished, routed, last: after.at(-1)?.errorCode, retry: await retry.count() });

      // Non-vacuous with step 1: the conversation that showed a failed reply shows one question and one reply, on the
      // screen and after a reload, so a retry that asked again or kept the failed reply fails here.
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      await seen(asked.first());
      const reloaded = await asked.count();
      check('3 the question shows once, before and after a reload', once === 1 && reloaded === 1 && after.map((m) => m.role).join() === 'user,assistant', { once, reloaded, roles: after.map((m) => m.role) });

      // The same conversation on a phone: the reply and the composer fit the width.
      await page.setViewportSize({ width: 390, height: 844 });
      await seen(asked.first());
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      await page.screenshot({ path: join(SHOTS, 'retried-390.png') });
      check('4 at 390 wide the conversation does not scroll sideways', overflow <= 1, { overflow });
      check('5 no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { demo: true },
);

finish();
