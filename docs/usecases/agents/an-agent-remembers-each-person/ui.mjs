// uc-135 an agent remembers each person, ui layer: docs/usecases/agents/an-agent-remembers-each-person/page.md, console
// steps 8 to 12. The console on its own stack and database, scripted model. James chats with the Branch Concierge and
// manages what it kept from the What I remember sheet; nothing here calls a service directly.
import { readFileSync } from 'node:fs';

import { check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill('j.richardson@harborpine.example');
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      // New chat opens on the agent the link names; the seeded Branch Concierge keeps memory on.
      await page.goto(`${consoleUrl}/chat?agent=ag_branch`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('combobox', { name: 'Agent' }).filter({ hasText: 'Branch Concierge' }).waitFor({ timeout: 120_000 });
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.fill('Remember that my timezone is Eastern.');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const notice = page.getByTestId('saved-to-memory').first();
      await notice.waitFor({ timeout: 120_000 });
      const said = await notice.innerText();
      check('8 the reply says what it saved', /Remembered: Eastern/.test(said), said);

      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('saved-to-memory').first().waitFor({ timeout: 120_000 });
      await page.getByTestId('open-memory').first().click();
      const sheet = page.getByTestId('memory-sheet');
      const row = sheet.locator('[data-testid="memory-row"][data-key="timezone"]');
      await row.waitFor({ timeout: 60_000 });
      check('9 What I remember lists it, also after a reload', (await row.getByTestId('memory-value').innerText()) === 'Eastern');

      await row.getByTestId('memory-edit').click();
      await row.getByTestId('memory-value-input').fill('Pacific');
      await row.getByTestId('memory-save').click();
      await sheet.getByText('Corrected by you').waitFor({ timeout: 60_000 });
      const shown = await sheet.locator('[data-testid="memory-row"][data-key="timezone"]').getByTestId('memory-value').innerText();
      check('10 a correction replaces the value and is marked Corrected by you', shown === 'Pacific', shown);

      const download = page.waitForEvent('download', { timeout: 60_000 });
      await sheet.getByTestId('memory-export').click();
      const file = JSON.parse(readFileSync(await (await download).path(), 'utf8'));
      check('11 export downloads the memory and its history', file.memories.some((m) => m.value === 'Pacific') && file.audit.some((a) => a.action === 'correct'), { memories: file.memories.length, audit: file.audit.map((a) => a.action) });

      await sheet.locator('[data-testid="memory-row"][data-key="timezone"]').getByTestId('memory-forget').click();
      await page.getByTestId('delete-memory-confirm-btn').click();
      await sheet.getByTestId('memory-empty').waitFor({ timeout: 60_000 });
      check('12 forgetting it leaves the sheet saying nothing is remembered', (await sheet.getByTestId('memory-empty').count()) === 1);
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
finish();
