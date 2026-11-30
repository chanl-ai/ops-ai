// uc-128 the default agent asks specialists, ui layer: docs/usecases/agents/the-default-agent-asks-specialists/page.md,
// console steps 4 to 8. The console on its own stack and database, scripted model, signed in through platform-service:
// James is a builder of team_ops, Priya its admin. Nothing here calls a service directly.
import { check, chromium, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';

const armed = (p) => (p.catch(() => undefined), p);

async function signIn(browser, consoleUrl, email, errors) {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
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
      const james = await signIn(browser, consoleUrl, 'j.richardson@harborpine.example', errors);
      await james.goto(`${consoleUrl}/settings/general`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const select = james.getByTestId('default-agent-select');
      await select.waitFor({ timeout: 120_000 });
      const off = await select.isDisabled();
      const hint = await james.getByText('A team admin changes this.').isVisible().catch(() => false);
      check('4 a builder sees the default agent control off, with the reason', off && hint, { off, hint });

      const priya = await signIn(browser, consoleUrl, 'p.shah@harborpine.example', errors);
      await priya.goto(`${consoleUrl}/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const row = priya.getByRole('row').filter({ hasText: 'Branch Concierge' }).first();
      await row.waitFor({ timeout: 120_000 });
      await row.getByRole('button', { name: 'Open menu' }).click();
      await priya.getByRole('menuitem', { name: 'Make default' }).click();
      const dialog = priya.getByRole('dialog');
      const title = await dialog.getByRole('heading').first().innerText({ timeout: 30_000 });
      const saved = armed(priya.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/chat/default-agent'), { timeout: 60_000 }));
      await dialog.getByRole('button', { name: 'Make default' }).click();
      const status = (await saved)?.status();
      const badge = await row.getByText('Default', { exact: true }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('5 an admin makes Branch Concierge the default: it asks first, saves and marks the row', /^Make Branch Concierge the default for .+\?$/.test(title) && status === 200 && badge, { title, status, badge });

      await priya.goto(`${consoleUrl}/chat`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const picker = priya.getByRole('combobox', { name: 'Agent' });
      await picker.waitFor({ timeout: 120_000 });
      const chosen = await picker.innerText();
      check('6 New chat starts on Branch Concierge without choosing', chosen.includes('Branch Concierge'), chosen.slice(0, 120));

      const box = priya.getByRole('textbox', { name: 'Message' });
      await box.fill('Hello');
      await priya.getByRole('button', { name: 'Send', exact: true }).click();
      await priya.waitForURL(/\/chat\/th_/, { timeout: 60_000 });
      await priya.getByText('I could not find that.').first().waitFor({ timeout: 60_000 }).catch(() => undefined);
      await box.fill('@Card');
      await priya.getByTestId('caret-menu').getByText('Card Dispute Resolver').click();
      const notice = priya.getByTestId('handover-notice');
      const noticeText = await notice.innerText({ timeout: 30_000 }).catch(() => '');
      check('7 typing @ hands the chat to Card Dispute Resolver, with a way back', /talking to Card Dispute Resolver/.test(noticeText) && /Back to Branch Concierge/.test(noticeText), { noticeText });

      const sent = armed(priya.waitForResponse((r) => r.request().method() === 'POST' && /\/messages$/.test(r.url()), { timeout: 120_000 }));
      await box.fill('Can I dispute a charge?');
      await priya.getByRole('button', { name: 'Send', exact: true }).click();
      await replyDone(await sent, 60_000);
      const credit = await priya.getByTestId('reply-agent').last().innerText({ timeout: 60_000 }).catch(() => '');
      await notice.getByRole('button', { name: 'Back to Branch Concierge' }).click();
      const gone = await notice.waitFor({ state: 'detached', timeout: 30_000 }).then(() => true, () => false);
      check('8 the reply is credited to Card Dispute Resolver, and Back ends the handover', credit === 'Card Dispute Resolver' && gone, { credit, gone });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
finish();
