// uc-1014 chat gives the conversation the screen, ui layer:
// docs/usecases/agents-service/chat-gives-the-conversation-the-screen.md. The demo stack: James chats with the advisor
// in team_ops with the Retail products knowledge base chosen, at 1280x800 and then at 390 wide.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, KB_PORT, asRole, check, chromium, consoleSignIn, evidenceDir, finish, replyDone, waitOrFail, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const kb = `http://127.0.0.1:${KB_PORT}`;
const AGENT = 'ag_advisor';
const BASE = 'Retail products';
const SHOTS = evidenceDir('uc-1014', 'screens');

await withUiStack(
  async (consoleUrl) => {
    const J = await asRole('builder', 'team_ops');
    const bases = (await (await fetch(`${kb}/v1/knowledge-bases?pageSize=100`, { headers: J })).json()).data?.data ?? [];
    const retail = bases.find((b) => b.name === BASE);
    if (!retail) throw new Error(`setup: no "${BASE}" knowledge base in ${JSON.stringify(bases.map((b) => b.name))}`);
    const created = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: AGENT, kbIds: [retail.id] }) })).json();
    if (!created.data) throw new Error(`setup: thread create answered ${JSON.stringify(created).slice(0, 300)}`);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, 'j.richardson@harborpine.example', 'northfield-demo', errors);
      await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: consoleUrl });
      mkdirSync(SHOTS, { recursive: true });
      const actions = page.getByRole('button', { name: 'Chat actions' });
      const log = page.locator('#main-content [role="log"]');
      const open = async () => {
        await page.goto(`${consoleUrl}/chat/${created.data.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('textbox', { name: 'Message' }).waitFor({ timeout: 120_000 });
      };

      // Step 1: measured on a chat with a message in it, on a laptop screen.
      await page.setViewportSize({ width: 1280, height: 800 });
      await open();
      await page.getByRole('textbox', { name: 'Message' }).fill('What does Priya Natarajan have with us?');
      const sent = page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }).catch(() => undefined);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await replyDone(await sent);
      // The bar is drawn once the flags have loaded; until then the shell still shows the site header.
      await waitOrFail('1 the chat draws its own bar', () => page.getByTestId('chat-bar').waitFor({ timeout: 30_000 }));
      await log.waitFor({ timeout: 60_000 });
      const size = await page.evaluate(() => {
        const main = document.querySelector('#main-content');
        const messages = main.querySelector('[role="log"]').getBoundingClientRect();
        const bars = [...main.querySelectorAll('header')]
          .map((h) => h.getBoundingClientRect())
          .filter((r) => r.height > 0 && r.top < messages.top)
          .map((r) => Math.round(r.height));
        return { bars, aboveMessages: Math.round(messages.top - main.getBoundingClientRect().top), messages: Math.round(messages.height), screen: window.innerHeight };
      });
      await page.screenshot({ path: join(SHOTS, 'chat-1280.png') });
      check('1 exactly one bar sits above the messages, at most 48px', size.bars.length === 1 && size.bars[0] <= 48, size);
      // A second row in any markup moves the messages down, which the count of header elements alone would miss.
      check('1 nothing but that bar pushes the messages down', size.aboveMessages <= 49, size);
      check('1 the messages take at least 75% of the screen height', size.messages >= 0.75 * size.screen, { ...size, share: Math.round((1000 * size.messages) / size.screen) / 10 });

      // Step 2: on a phone the bar keeps the title, and the rest is in the more menu.
      await page.setViewportSize({ width: 390, height: 844 });
      await open();
      const menu = page.getByRole('menu');
      const dialog = page.getByRole('dialog');
      const item = (name) => menu.getByRole('menuitem', { name });
      const openMenu = async () => {
        await actions.click();
        await menu.waitFor({ timeout: 15_000 });
      };
      const focusBack = async (name) => {
        const back = await page
          .waitForFunction(() => document.activeElement?.getAttribute('aria-label') === 'Chat actions', undefined, { timeout: 5_000 })
          .then(() => true, () => false);
        const on = await page.evaluate(() => {
          const el = document.activeElement;
          return `${el?.tagName} ${el?.getAttribute('aria-label') ?? el?.textContent?.slice(0, 40) ?? ''}`;
        });
        check(name, back, { focusOn: on });
      };
      await waitOrFail('2 the chat actions button is on a phone', () => actions.waitFor({ timeout: 30_000 }));
      await openMenu();
      const offered = {
        agent: await menu.locator(`a[href="/build/agents/${AGENT}"]`).count(),
        knowledge: await item(`Knowledge: ${BASE}`).count(),
        settings: await item('Thread settings').count(),
        memory: await item('Memory').count(),
        share: await item('Share').count(),
      };
      await page.screenshot({ path: join(SHOTS, 'menu-390.png') });
      check('2 the more menu offers the agent, knowledge, thread settings, memory and Share', Object.values(offered).every((n) => n === 1), offered);
      await page.keyboard.press('Escape');
      await menu.waitFor({ state: 'hidden', timeout: 15_000 });
      await focusBack('2 closing the more menu returns focus to its button');

      // Step 3: each panel opens from the menu, closes, and hands focus back to the button that led to it.
      for (const [label, panel] of [
        ['Thread settings', dialog.filter({ hasText: 'Thread settings' })],
        ['Memory', page.getByTestId('memory-sheet')],
      ]) {
        await openMenu();
        await item(label).click();
        if (!(await waitOrFail(`3 ${label} opens from the more menu`, () => panel.waitFor({ timeout: 30_000 })))) continue;
        check(`3 ${label} opens from the more menu`, true);
        await page.keyboard.press('Escape');
        await panel.waitFor({ state: 'hidden', timeout: 15_000 });
        await focusBack(`3 closing ${label} returns focus to the more button`);
      }
      await openMenu();
      await item('Share').click();
      const copied = await waitOrFail('3 Share says the link is copied', () => page.getByText('Link copied.', { exact: false }).first().waitFor({ timeout: 15_000 }));
      const link = await page.evaluate(() => navigator.clipboard.readText());
      check('3 Share copies the chat link from the more menu', copied && link === `${consoleUrl}/chat/${created.data.id}`, { link });
      await focusBack('3 after Share focus is back on the more button');

      // Step 4: the phone bar draws no chip, so the chip in the knowledge dialog is where a base comes off the chat.
      await openMenu();
      await item(`Knowledge: ${BASE}`).click();
      const picker = page.getByRole('dialog', { name: 'Knowledge' });
      // The search list's own items: its library sets their role, so the text finds them.
      const chosen = picker.locator('[cmdk-item]').filter({ hasText: BASE });
      if (await waitOrFail('4 the knowledge list opens from the more menu', () => chosen.waitFor({ timeout: 30_000 }))) {
        check('4 the base chosen for the chat is ticked', (await chosen.getAttribute('aria-checked')) === 'true');
        const saved = page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().includes(`/threads/${created.data.id}`), { timeout: 30_000 }).then((r) => r.status(), () => 'no request');
        // The dialog shows the chosen bases as chips above the list; the chip's button is what a person taps to drop one.
        await picker.getByRole('button', { name: `Remove ${BASE}` }).click({ timeout: 15_000 });
        const status = await saved;
        await page.keyboard.press('Escape');
        await picker.waitFor({ state: 'hidden', timeout: 15_000 });
        await focusBack('4 closing the knowledge list returns focus to the more button');
        // Read after a reload, so the answer is what the server kept.
        await open();
        await openMenu();
        const after = { add: await item('Add knowledge').count(), still: await item(`Knowledge: ${BASE}`).count() };
        check('4 the knowledge base is removed on a phone', status === 200 && after.add === 1 && after.still === 0, { status, ...after });
        await page.keyboard.press('Escape');
        await menu.waitFor({ state: 'hidden', timeout: 15_000 });
      }

      // Step 5: last, since it leaves the chat.
      await openMenu();
      await menu.locator(`a[href="/build/agents/${AGENT}"]`).click({ timeout: 15_000 });
      const there = await page.waitForURL((u) => u.pathname.startsWith(`/build/agents/${AGENT}`), { timeout: 60_000 }).then(() => true, () => false);
      check('5 the agent opens from the more menu', there, page.url());
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { demo: true, platform: true },
);
finish();
