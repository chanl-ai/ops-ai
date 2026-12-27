// uc-1014 chat gives the conversation the screen, ui layer:
// docs/usecases/agents-service/chat-gives-the-conversation-the-screen.md. The demo stack: James chats with the advisor
// in team_ops with the Retail products knowledge base chosen, at 1280x800 and then at 390 wide.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, KB_PORT, asRole, check, chromium, consoleSignIn, evidenceDir, expectSampleDataOn, finish, replyDone, waitOrFail, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const kb = `http://127.0.0.1:${KB_PORT}`;
const AGENT = 'ag_advisor';
const BASE = 'Retail products';
const SHOTS = evidenceDir('uc-1014', 'screens');
// 190 characters with spaces, so it is cut by the bar's width and never by one unbreakable word.
const LONG_TITLE = 'Quarterly review of the retail product range for the northern branches '.repeat(3).slice(0, 190).trim().padEnd(190, 'x');
// Step 7 opens the header search on the new chat page; no service answers its recent and query reads yet.
expectSampleDataOn('/chat');

await withUiStack(
  async (consoleUrl) => {
    const J = await asRole('builder', 'team_ops');
    const bases = (await (await fetch(`${kb}/v1/knowledge-bases?pageSize=100`, { headers: J })).json()).data?.data ?? [];
    const retail = bases.find((b) => b.name === BASE);
    if (!retail) throw new Error(`setup: no "${BASE}" knowledge base in ${JSON.stringify(bases.map((b) => b.name))}`);
    const created = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: AGENT, kbIds: [retail.id] }) })).json();
    if (!created.data) throw new Error(`setup: thread create answered ${JSON.stringify(created).slice(0, 300)}`);
    // A second chat for steps 6 and 8, with a title of 190 characters; step 8 deletes it.
    const long = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: AGENT, kbIds: [retail.id] }) })).json();
    if (!long.data) throw new Error(`setup: second thread create answered ${JSON.stringify(long).slice(0, 300)}`);
    const titled = await fetch(`${agents}/v1/threads/${long.data.id}`, { method: 'PATCH', headers: J, body: JSON.stringify({ title: LONG_TITLE }) });
    if (!titled.ok) throw new Error(`setup: a 190-character title answered ${titled.status} ${(await titled.text()).slice(0, 300)}`);
    let deleted = false;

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
        // The dialog shows the chosen bases as chips below the list; the chip's button is what a person taps to drop one.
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

      // Step 6: a title as long as the service keeps must not push the knowledge button or a base's remove button out of
      // the bar, and keyboard focus shows the whole title. A bar under 480px keeps the button in the more menu (step 2).
      // At 768 the open side menu leaves 492px, which keeps the button in the bar and folds the chips into the Knowledge
      // list. The chat list must stay folded here: open, it takes the bar under 480px.
      const bar = page.getByTestId('chat-bar');
      // By accessible name: a folded button also says how many bases are chosen, which its aria-label does not always carry.
      const knowledge = bar.getByRole('button', { name: /^(Knowledge(, \d+ selected)?|Add knowledge)$/ });
      const title = bar.locator('button').filter({ hasText: LONG_TITLE });
      const remove = bar.getByRole('button', { name: `Remove ${BASE}` });
      // Whether a button is whole inside the window and every box that cuts what overflows it, with nothing over it.
      const measure = (button) =>
        button.evaluate((el) => {
          const r = el.getBoundingClientRect();
          const inside = (o) => r.width > 0 && r.left >= o.left - 1 && r.right <= o.right + 1 && r.top >= o.top - 1 && r.bottom <= o.bottom + 1;
          const cutBy = inside({ left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight }) ? [] : ['window'];
          for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
            const s = getComputedStyle(box);
            if ((box.dataset.testid === 'chat-bar' || s.overflowX !== 'visible' || s.overflowY !== 'visible') && !inside(box.getBoundingClientRect())) cutBy.push(`${box.tagName.toLowerCase()}.${String(box.className).split(' ').slice(0, 3).join('.')}`);
          }
          const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return { button: [Math.round(r.left), Math.round(r.right), Math.round(r.top), Math.round(r.bottom)], window: window.innerWidth, cutBy, onTop: !!at && el.contains(at) };
        });
      const whole = (box) => box.cutBy.length === 0 && box.onTop;
      for (const [width, menuOpen] of [[1280], [1000], [768], [768, true]]) {
        const at = menuOpen ? `${width} with the side menu open` : `${width}`;
        await page.setViewportSize({ width, height: 800 });
        await page.goto(`${consoleUrl}/chat/${long.data.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        if (!(await waitOrFail(`6 at ${at} the knowledge button is in the bar under a 190-character title`, () => knowledge.waitFor({ state: 'attached', timeout: 60_000 })))) continue;
        const sideMenu = bar.getByRole('button', { name: 'Toggle Sidebar' });
        // The chip is in the page whether it is shown or folded away, so wait for it before asking which.
        await waitOrFail(`6 at ${at} the chosen base has its remove button`, () => bar.locator(`button[aria-label="Remove ${BASE}"]`).waitFor({ state: 'attached', timeout: 30_000 }));
        // The menu may already be open, so it is clicked only while the chips still show.
        const opensMenu = menuOpen && (await remove.isVisible());
        if (opensMenu) {
          await waitOrFail(`6 at ${at} the side menu opens`, () => sideMenu.click({ timeout: 10_000 }));
          // The menu slides open, so the bar is measured once its width has stopped changing.
          await page.evaluate(() => delete window.barWidth);
          const settled = () => {
            const width = document.querySelector('[data-testid="chat-bar"]').getBoundingClientRect().width;
            const same = width === window.barWidth;
            window.barWidth = width;
            return same;
          };
          await waitOrFail(`6 at ${at} the bar stops resizing`, () => page.waitForFunction(settled, undefined, { polling: 250, timeout: 10_000 }));
        }
        // Measured before any click: a click scrolls its target into view, which would hide a cut button.
        const box = { ...(await measure(knowledge)), longTitle: (await title.count()) === 1 };
        await page.screenshot({ path: join(SHOTS, `long-title-${width}${menuOpen ? '-menu' : ''}.png`) });
        check(`6 at ${at} the knowledge button is whole inside the bar under a 190-character title`, box.longTitle && whole(box), box);
        const folded = width === 768 && !(await remove.isVisible());
        // Without this the checks on the folded list below could all be skipped and the step still pass.
        if (menuOpen) check(`6 at ${at} the chips are folded into the Knowledge list`, folded);
        if (!folded && (await waitOrFail(`6 at ${at} the remove button is shown in the bar`, () => remove.waitFor({ timeout: 5_000 })))) {
          const dropped = await measure(remove);
          check(`6 at ${at} Remove ${BASE} is whole inside the window and on top`, whole(dropped), dropped);
        }
        // A tooltip does not open when focus comes within milliseconds of the pointer leaving another one.
        await page.mouse.move(width / 2, 600);
        await page.waitForTimeout(600);
        const named = await title
          .focus({ timeout: 10_000 })
          .then(() => page.getByRole('tooltip').filter({ hasText: LONG_TITLE }).waitFor({ state: 'attached', timeout: 5_000 }))
          .then(() => true, () => false);
        check(`6 at ${at} focus on the cut title shows the whole title in a tooltip`, named, { tooltips: await page.getByRole('tooltip').allTextContents() });
        await page.keyboard.press('Escape');
        const opened = await knowledge
          .click({ timeout: 10_000 })
          .then(() => knowledge.and(page.locator('[data-state="open"]')).waitFor({ timeout: 10_000 }))
          .then(() => true, () => false);
        check(`6 at ${at} the knowledge button opens its list when clicked`, opened);
        if (folded && opened) {
          const onSearch = await page.waitForFunction(() => document.activeElement?.hasAttribute('cmdk-input'), undefined, { timeout: 5_000 }).then(() => true, () => false);
          const on = await page.evaluate(() => `${document.activeElement?.tagName} ${document.activeElement?.getAttribute('aria-label') ?? ''}`);
          check(`6 at ${at} opening the folded list puts focus on its search box`, onSearch, { focusOn: on });
          const listed = page.getByRole('dialog').filter({ has: page.locator('[cmdk-input]') }).getByRole('button', { name: `Remove ${BASE}` });
          if (await waitOrFail(`6 at ${at} the folded list holds the remove button`, () => listed.waitFor({ timeout: 5_000 }))) {
            const dropped = await measure(listed);
            check(`6 at ${at} Remove ${BASE} in the folded list is whole inside the window and on top`, whole(dropped), dropped);
            // Last, since it takes the base off this chat: the button leaves with its chip, so focus has to move.
            const kept = await listed
              .click({ timeout: 10_000 })
              .then(() => listed.waitFor({ state: 'detached', timeout: 10_000 }))
              .then(() => page.waitForFunction(() => document.activeElement?.hasAttribute('cmdk-input'), undefined, { timeout: 5_000 }))
              .then(() => true, () => false);
            check(`6 at ${at} removing ${BASE} in the list leaves focus on its search box`, kept);
          }
        }
        await page.keyboard.press('Escape');
        // The console keeps the side menu open across visits, so put it back for the steps that follow.
        if (opensMenu) await sideMenu.click({ timeout: 10_000 }).catch(() => undefined);
      }

      // Step 7: the search has no button of its own to hand focus back to, so closing it returns to the message box.
      // On the new chat page, where the search's sample reads are expected.
      await page.setViewportSize({ width: 1280, height: 800 });
      await page.goto(`${consoleUrl}/chat`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const message = page.getByRole('textbox', { name: 'Message' });
      await message.waitFor({ timeout: 120_000 });
      await message.click();
      const focused = () => message.evaluate((el) => el === document.activeElement);
      const before = await focused();
      await page.keyboard.press('ControlOrMeta+k');
      const search = page.getByPlaceholder(/^Search /).first();
      if (await waitOrFail('7 Cmd/Ctrl+K opens the search from the message box', () => search.waitFor({ timeout: 15_000 }))) {
        await page.keyboard.press('Escape');
        await search.waitFor({ state: 'hidden', timeout: 15_000 });
        const back = await page.waitForFunction((el) => el === document.activeElement, await message.elementHandle(), { timeout: 5_000 }).then(() => true, () => false);
        const on = await page.evaluate(() => `${document.activeElement?.tagName} ${document.activeElement?.getAttribute('aria-label') ?? ''}`);
        check('7 closing the search with Escape returns focus to the message box', before && back, { focusedBefore: before, focusOn: on });
      }

      // Step 8: the page still shows the deleted chat until it moves on; asking for that chat again would answer 404.
      await page.goto(`${consoleUrl}/chat/${long.data.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      if (await waitOrFail('8 the chat to delete opens', () => actions.waitFor({ timeout: 60_000 }))) {
        await page.waitForLoadState('networkidle');
        const notFound = [];
        const note = (r) => {
          if (r.status() === 404) notFound.push(`${r.request().method()} ${new URL(r.url()).pathname}`);
        };
        page.on('response', note);
        await openMenu();
        await item('Delete').click();
        const gone = page.waitForResponse((r) => r.request().method() === 'DELETE' && r.url().includes(`/threads/${long.data.id}`), { timeout: 30_000 }).then((r) => r.status(), () => 'no request');
        await page.getByTestId('delete-chat-confirm-btn').click({ timeout: 15_000 });
        const status = await gone;
        const left = await page.waitForURL((u) => u.pathname === '/chat', { timeout: 30_000 }).then(() => true, () => false);
        // Every read the delete set off has answered, the deleted chat's own included had one been asked.
        await page.waitForLoadState('networkidle');
        page.off('response', note);
        deleted = typeof status === 'number' && status < 300;
        check('8 deleting the open chat asks for nothing that answers 404 and opens a new chat', deleted && left && notFound.length === 0, { status, left, notFound });
      }
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
      if (!deleted) await fetch(`${agents}/v1/threads/${long.data.id}`, { method: 'DELETE', headers: J }).catch(() => undefined);
    }
  },
  { demo: true, platform: true },
);
finish();
