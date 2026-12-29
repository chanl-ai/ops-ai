// uc-673 a scanned file attached in chat is read with OCR and reaches the agent whole, ui layer:
// docs/usecases/agents-service/scanned-chat-attachment.md, story S4. Headless Chromium against a console whose chat
// calls agents-service on the scripted model, with files-service, documents-service and kb-service of the run's own.
// A banker attaches a page that is only a scan, asks about it, and the answer cites the scan's page. Then whole folders:
// what can't be taken is named and holds nothing back, a message takes as many files as the server says, and a lost
// connection is made good by trying again.
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { AGENTS_PORT, check, chromium, evidenceDir, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const TEAM = { 'X-Team-Id': 'team_ops' };
const armed = (p) => (p.catch(() => undefined), p);
// A page that is only a picture of "LATE PAYMENT FEE / The fee is 25 dollars.": no text layer.
const SCAN = fileURLToPath(new URL('../../../../packages/ops_ingest/tests/fixtures/scanned.pdf', import.meta.url));
const api = async (path, init = {}) => (await fetch(`${agents}${path}`, { ...init, headers: { ...TEAM, 'Content-Type': 'application/json', ...(init.headers ?? {}) } })).json();
// A folder on disk with these files, each paper's words its own so that storage never answers with another one's.
const disk = mkdtempSync(join(tmpdir(), 'uc-673-'));
const papers = (n, at) => Array.from({ length: n }, (_, i) => `${at}paper-${i + 1}.txt`);
const folder = (name, files) => {
  const root = join(disk, name);
  mkdirSync(root, { recursive: true });
  for (const f of files) {
    mkdirSync(dirname(join(root, f)), { recursive: true });
    writeFileSync(join(root, f), `${name}/${f}: the fee is ${f.length} dollars.`);
  }
  return root;
};
// Not the number the console is told where none is set, so a console that counts by a number of its own is caught.
const MAX = 40;
const MESSAGES = /\/v1\/threads\/[^/]+\/runs\/stream$/;

await withUiStack(async (consoleUrl) => {
  const agent = (await api('/chat/agents')).data[0].id;
  const tid = (await api('/chat/threads', { method: 'POST', body: JSON.stringify({ agentId: agent, kbIds: [] }) })).data.id;
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    await page.addInitScript(() => sessionStorage.setItem('ops-team', 'team_ops'));
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.goto(`${consoleUrl}/chat/${tid}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    const box = page.getByRole('textbox', { name: 'Message' });
    await box.waitFor({ timeout: 120_000 });

    await page.getByTestId('chat-attach').click();
    await page.getByRole('dialog').locator('input[type="file"]').first().setInputFiles(SCAN);
    await page.getByRole('dialog').locator('[data-phase="ready"]').first().waitFor({ timeout: 60_000 });
    await page.getByTestId('add-documents-submit').click();
    const ready = await page.getByTestId('chat-attached-file').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
    await box.fill('What is the late payment fee?');
    const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 180_000 }));
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    await replyDone(await sent, 120_000);
    const marker = page.getByRole('button', { name: /^Citation \d+: scanned\.pdf/ }).last();
    const cited = await marker.waitFor({ timeout: 60_000 }).then(() => true, () => false);
    if (cited) await marker.click();
    const location = cited ? await page.getByRole('dialog').getByTestId('citation-location').innerText().catch(() => '') : '';
    const last = (await api(`/chat/threads/${tid}`)).data.messages.at(-1);
    mkdirSync(evidenceDir('673', 'screens'), { recursive: true });
    await page.screenshot({ path: join(evidenceDir('673', 'screens'), 'chat.png'), fullPage: false });
    check('1 a scanned attachment is read by OCR and the answer cites its page', ready && cited && /scanned\.pdf · p\.1/.test(location), { ready, cited, location, reply: last?.content?.slice(0, 160), citations: last?.citations?.map((c) => `${c.title} p${c.page}`) });
    const step = async (name, body) => {
      try {
        await body();
      } catch (e) {
        check(name, false, String(e).slice(0, 400));
        await page.screenshot({ path: join(evidenceDir('673', 'screens'), `red-${name.slice(0, 1)}.png`) });
        await fresh();
      }
    };
    const dialog = page.getByRole('dialog');
    const add = page.getByTestId('add-documents-submit');
    const attach = async () => {
      await page.getByTestId('chat-attach').click();
      await dialog.locator('input[type="file"]:not([disabled])').first().waitFor({ state: 'attached', timeout: 30_000 });
    };
    const closed = async () => {
      await page.keyboard.press('Escape');
      await dialog.waitFor({ state: 'detached', timeout: 10_000 });
    };
    // A message with nothing attached: the box forgets its files with the page.
    const fresh = async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await box.waitFor({ timeout: 60_000 });
    };
    const choose = (dir) => dialog.getByTestId('add-documents-upload-folder').setInputFiles(dir, { timeout: 10_000 });
    const rows = (phase) => dialog.locator(phase ? `[data-phase="${phase}"]` : '[data-phase]');
    const settled = (n, phase = 'ready') => rows(phase).nth(n - 1).waitFor({ timeout: 60_000 });
    const note = () => dialog.getByTestId('add-documents-upload-folder-note').innerText({ timeout: 10_000 });
    const leftOut = dialog.getByTestId('add-documents-upload-left-out');
    const attached = async (files) => {
      await page.getByTestId('chat-attached-files').filter({ hasText: `${files} files` }).waitFor({ timeout: 30_000 });
      await dialog.waitFor({ state: 'detached', timeout: 30_000 });
    };
    const loans = folder('Loans', [...papers(12, ''), ...papers(2, 'annex/'), 'photo-1.gif', 'photo-2.heic', 'annex/photo-3.gif', '.DS_Store']);

    const TAKEN = '2 a folder chosen twice adds each paper once, subfolders too, and one line names the pictures left out';
    await step(TAKEN, async () => {
      await attach();
      await choose(loans);
      await settled(14);
      await choose(loans);
      await dialog.getByText('Every file of this folder that can be added is already here.').waitFor({ timeout: 10_000 });
      const line = await leftOut.innerText();
      await leftOut.getByRole('button').click();
      const names = await leftOut.getByRole('listitem').allInnerTexts();
      check(TAKEN, (await rows().count()) === 14 && line === '3 files left out: not an accepted type' && names.length === 3 && ['photo-1.gif', 'photo-2.heic', 'annex/photo-3.gif'].every((n) => names.some((t) => t.startsWith(n))), { rows: await rows().count(), line, names });
      await add.click();
      await attached(14);
    });

    const AGAIN = '3 the box has the focus after Add, and the same folder chosen for the same message adds nothing';
    await step(AGAIN, async () => {
      await fresh();
      await attach();
      await choose(loans);
      await settled(14);
      await add.click();
      await attached(14);
      const focused = await box.evaluate((el) => el === document.activeElement);
      await attach();
      await choose(loans);
      const said = await note();
      check(AGAIN, focused && said === 'Every file of this folder that can be added is already here.' && (await rows().count()) === 0 && (await add.isDisabled()), { focused, said });
      await closed();
    });

    const NOTHING = '4 a folder with nothing to take, and an empty one, say so and add nothing';
    await step(NOTHING, async () => {
      await attach();
      await choose(folder('Pictures', ['a.gif', 'b.heic']));
      const pictures = await note();
      // A browser answers an empty folder with no files at all.
      await dialog.getByTestId('add-documents-upload-folder').evaluate((el) => el.dispatchEvent(new Event('cancel')));
      const empty = await note();
      check(NOTHING, pictures === 'This folder has no file that can be added here.' && /has no files in it/.test(empty) && (await add.isDisabled()), { pictures, empty });
      await closed();
    });

    const LIMIT = "5 a folder past the server's number adds its first files by name and names the rest, and one more by hand holds Add back";
    await step(LIMIT, async () => {
      await fresh();
      await attach();
      await choose(folder('First', papers(4, '')));
      await settled(4);
      await add.click();
      await attached(4);
      await attach();
      const byHand = (name) => dialog.locator('input[type="file"]').first().setInputFiles({ name, mimeType: 'text/plain', buffer: Buffer.from(`By hand: ${name}`) });
      // A file the chat never takes has no place among the ones that count.
      await byHand('by-hand.gif');
      await settled(1, 'error');
      await choose(folder('Archive', papers(MAX + 3, '')));
      const fits = MAX - 4;
      await settled(fits);
      const said = await note();
      const line = await leftOut.innerText();
      await leftOut.getByRole('button').click();
      const names = (await leftOut.getByRole('listitem').allInnerTexts()).map((t) => t.split(' ')[0]);
      await byHand('one-more.txt');
      await settled(fits + 1);
      const off = await add.isDisabled();
      const alert = await dialog.getByRole('alert').innerText({ timeout: 5000 });
      for (const name of ['one-more.txt', 'by-hand.gif']) await dialog.getByRole('button', { name: `Remove ${name}` }).click();
      check(LIMIT, said === `Found ${MAX + 3} files to add, and a message takes ${MAX}. The first ${fits} by name were added.` && line === '7 files left out: more than a message takes' && names[0] === `paper-${fits + 1}.txt` && names.at(-1) === `paper-${MAX + 3}.txt` && off && alert === `A message takes ${MAX} files, and 4 are attached. Remove 1 to continue.`, { said, line, names, off, alert });
      await add.click();
      await attached(MAX);
    });

    const PHONE = '6 at 390 wide a full message keeps Send on the screen, opens to its names, and goes out whole';
    await step(PHONE, async () => {
      await fresh();
      await attach();
      await choose(folder('Phone', papers(MAX, '')));
      await settled(MAX);
      await add.click();
      await attached(MAX);
      await page.setViewportSize({ width: 390, height: 844 });
      const count = page.getByTestId('chat-attached-files');
      const send = page.getByRole('button', { name: 'Send', exact: true });
      const at = await send.boundingBox({ timeout: 10_000 });
      const said = await count.innerText({ timeout: 10_000 });
      await count.click();
      const names = page.getByTestId('chat-attached-file');
      const before = await names.count();
      await page.getByRole('button', { name: 'Remove paper-1.txt' }).first().click();
      const after = await names.count();
      await page.screenshot({ path: join(evidenceDir('673', 'screens'), 'phone.png') });
      await page.keyboard.press('Escape');
      await box.fill('What is the fee?');
      const going = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 60_000 }));
      await send.click();
      const answer = await going;
      const files = JSON.parse(answer.request().postData()).message.attachments.length;
      await replyDone(answer, 120_000);
      check(PHONE, said === `${MAX} files` && before === MAX && at.y + at.height <= 844 && after === before - 1 && answer.status() === 200 && files === after, { said, at, before, after, status: answer.status(), files });
      await page.setViewportSize({ width: 1440, height: 1000 });
    });

    const LOST = '7 after a lost connection the files that arrived stay and the others are tried again together';
    await step(LOST, async () => {
      let cut = true;
      let n = 0;
      await page.route('**/*', (route) => (cut && route.request().method() === 'PUT' && ++n % 3 === 0 ? route.abort() : route.fallback()));
      await attach();
      await choose(folder('Lost', papers(9, '')));
      await settled(3, 'error');
      await settled(6);
      cut = false;
      await dialog.getByTestId('add-documents-upload-retry-all').click();
      await settled(9);
      check(LOST, (await rows().count()) === 9 && (await add.innerText()) === 'Add 9 files', { rows: await rows().count() });
      await closed();
    });

    const UNREAD = "8 while the server's number can't be read two dropped folders wait, and Try again adds both";
    await step(UNREAD, async () => {
      // A browser that has read nothing yet: this one keeps the number it read before.
      const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
      const first = await context.newPage();
      await first.addInitScript(() => sessionStorage.setItem('ops-team', 'team_ops'));
      const limits = '**/v1/chat-targets/limits';
      await first.route(limits, (route) => route.abort());
      await first.goto(`${consoleUrl}/chat/${tid}`, { waitUntil: 'domcontentloaded', timeout: 60_000 });
      await first.getByTestId('chat-attach').click({ timeout: 60_000 });
      const opened = first.getByRole('dialog');
      const retry = opened.getByTestId('add-documents-upload-room-retry');
      await retry.waitFor({ timeout: 60_000 });
      const button = opened.locator('button', { hasText: 'Choose a folder' });
      const waited = await button.isDisabled();
      const zone = await opened.locator('[role="button"][aria-label^="Drop files"]').boundingBox();
      const cdp = await context.newCDPSession(first);
      // The browser gives a drop up when the page is still drawing the one before, so each is made until it arrives.
      await first.evaluate(() => {
        window.drops = 0;
        window.addEventListener('drop', () => (window.drops += 1), true);
      });
      for (const [n, dir] of [folder('Early', papers(3, '')), folder('Late', papers(2, ''))].entries())
        for (let tries = 0; tries < 10 && (await first.evaluate(() => window.drops)) === n; tries++) {
          for (const type of ['dragEnter', 'dragOver', 'drop'])
            await cdp.send('Input.dispatchDragEvent', { type, x: zone.x + zone.width / 2, y: zone.y + zone.height / 2, data: { items: [], files: [dir], dragOperationsMask: 1 } });
          await first.waitForFunction((had) => window.drops > had, n, { timeout: 500 }).catch(() => undefined);
        }
      const held = await opened.getByText('are added as soon as it is known').waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await first.unroute(limits);
      await retry.click();
      await opened.locator('[data-testid="add-documents-upload-folder"]:not([disabled])').waitFor({ state: 'attached', timeout: 30_000 });
      const both = await opened.locator('[data-phase="ready"]').nth(4).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check(UNREAD, waited && held && both && (await retry.count()) === 0 && (await button.isEnabled()), { waited, held, rows: await opened.locator('[data-phase]').count() });
      await context.close();
    });
    check('no page errors', errors.length === 0, errors);
  } finally {
    rmSync(disk, { recursive: true, force: true });
    await browser.close();
  }
}, { agentsEnv: { OPS_CHAT_FILES_PER_MESSAGE: String(MAX) } });

// The same dialog on a stack that sets no number.
await withUiStack(async (consoleUrl) => {
  const browser = await chromium.launch();
  const UNSET = '9 where no number is set the dialog takes 50 files of a folder of 60 and names the other 10';
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    await page.addInitScript(() => sessionStorage.setItem('ops-team', 'team_ops'));
    const agent = (await api('/chat/agents')).data[0].id;
    const tid = (await api('/chat/threads', { method: 'POST', body: JSON.stringify({ agentId: agent, kbIds: [] }) })).data.id;
    await page.goto(`${consoleUrl}/chat/${tid}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('chat-attach').click({ timeout: 120_000 });
    const dialog = page.getByRole('dialog');
    await dialog.locator('[data-testid="add-documents-upload-folder"]:not([disabled])').waitFor({ state: 'attached', timeout: 30_000 });
    await dialog.getByTestId('add-documents-upload-folder').setInputFiles(folder('Many', papers(60, '')));
    await dialog.locator('[data-phase="ready"]').nth(49).waitFor({ timeout: 60_000 });
    const leftOut = dialog.getByTestId('add-documents-upload-left-out');
    await leftOut.getByRole('button').click();
    const named = await leftOut.getByRole('listitem').count();
    const rows = await dialog.locator('[data-phase]').count();
    const add = page.getByTestId('add-documents-submit');
    const label = await add.innerText();
    await add.click();
    const kept = await page.getByTestId('chat-attached-files').filter({ hasText: '50 files' }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
    check(UNSET, rows === 50 && named === 10 && label === 'Add 50 files' && kept, { rows, named, label, kept });
  } catch (e) {
    check(UNSET, false, String(e).slice(0, 400));
  } finally {
    rmSync(disk, { recursive: true, force: true });
    await browser.close();
  }
});

finish();
