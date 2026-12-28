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
        await page.reload({ waitUntil: 'domcontentloaded' });
      }
    };
    const dialog = page.getByRole('dialog');
    const add = page.getByTestId('add-documents-submit');
    const attach = async () => {
      await page.getByTestId('chat-attach').click();
      await dialog.locator('input[type="file"]:not([disabled])').first().waitFor({ state: 'attached', timeout: 30_000 });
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
      await dialog.getByText('Every file of this folder that can be added is already in the list.').waitFor({ timeout: 10_000 });
      const line = await leftOut.innerText();
      await leftOut.getByRole('button').click();
      const names = await leftOut.getByRole('listitem').allInnerTexts();
      check(TAKEN, (await rows().count()) === 14 && line === '3 files left out: not an accepted type' && names.length === 3 && ['photo-1.gif', 'photo-2.heic', 'annex/photo-3.gif'].every((n) => names.some((t) => t.startsWith(n))), { rows: await rows().count(), line, names });
      await add.click();
      await attached(14);
    });

    const NOTHING = '3 a folder with nothing to take, and an empty one, say so and add nothing';
    await step(NOTHING, async () => {
      await attach();
      await choose(folder('Pictures', ['a.gif', 'b.heic']));
      const pictures = await note();
      // A browser answers an empty folder with no files at all.
      await dialog.getByTestId('add-documents-upload-folder').evaluate((el) => el.dispatchEvent(new Event('cancel')));
      const empty = await note();
      check(NOTHING, pictures === 'This folder has no file that can be added here.' && /has no files in it/.test(empty) && (await add.isDisabled()), { pictures, empty });
      await page.keyboard.press('Escape');
    });

    const LIMIT = "4 a folder past the server's number adds its first files by name, names the rest, and one more by hand holds Add back";
    await step(LIMIT, async () => {
      const max = (await api('/v1/chat-targets/limits')).data.filesPerMessage;
      const held = await page.getByTestId('chat-attached-files').count() ? 14 : 0;
      await attach();
      await choose(folder('Archive', papers(max + 3, '')));
      const fits = max - held;
      await settled(fits);
      const said = await note();
      const line = await leftOut.innerText();
      await leftOut.getByRole('button').click();
      const names = (await leftOut.getByRole('listitem').allInnerTexts()).map((t) => t.split(' ')[0]);
      await dialog.locator('input[type="file"]').first().setInputFiles({ name: 'one-more.txt', mimeType: 'text/plain', buffer: Buffer.from('One more.') });
      await settled(fits + 1);
      const off = await add.isDisabled();
      const alert = await dialog.getByRole('alert').innerText({ timeout: 5000 });
      await dialog.getByRole('button', { name: 'Remove one-more.txt' }).click();
      check(LIMIT, held === 14 && said === `This folder has ${max + 3} files to add and a message takes ${max}. The first ${fits} by name were added.` && line.startsWith(`${17} files left out`) && names[0] === `paper-${fits + 1}.txt` && names.at(-1) === `paper-${max + 3}.txt` && off && alert === `A message takes ${max} files, and 14 are attached. Remove 1 to continue.`, { max, held, said, line, names, off, alert });
      await add.click();
      await attached(max);
    });

    const PHONE = '5 at 390 wide a full message keeps Send on the screen, opens to its names, and goes out whole';
    await step(PHONE, async () => {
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
      check(PHONE, said === `${before} files` && at.y + at.height <= 844 && after === before - 1 && answer.status() === 200 && files === after, { said, at, before, after, status: answer.status(), files });
      await page.setViewportSize({ width: 1440, height: 1000 });
    });

    const LOST = '6 after a lost connection the files that arrived stay and the others are tried again together';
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
    });
    check('no page errors', errors.length === 0, errors);
  } finally {
    rmSync(disk, { recursive: true, force: true });
    await browser.close();
  }
});

finish();
