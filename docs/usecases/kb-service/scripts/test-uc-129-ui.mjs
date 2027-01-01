// uc-129 a builder adds documents to a knowledge base by uploading them or picking them from Files, ui layer:
// docs/usecases/knowledge/add-documents-from-files.md. Signed in through platform-service as James; one PDF is put in
// Files first, then the console uploads a second and picks the first in one Upload files dialog (Add data source → Upload files).
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { FILES_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, shootBothWidths, videoToGif, withUiStack } from '@ops-ai/usecase-runner/harness';
import { readRun, untilEnded } from '../../lib/sync_runs.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const NAME = `Branch documents ${TAG}`;
const PDFS = join(ROOT, 'services/kb-service/seed/pdfs');
const UPLOADED = 'branch-operations-manual.pdf';
const PICKED = `retail-product-sheet-${TAG}.pdf`;
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

/** Puts a PDF in Files as James through the three upload calls, the way the console's FileUpload does. */
async function putInFiles(H, name, bytes) {
  const digest = createHash('sha256').update(bytes).digest('hex');
  const ticket = (await (await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ name, size: bytes.length, mime: 'application/pdf', purpose: 'knowledge_source', digest }) })).json()).data;
  await fetch(new URL(ticket.uploadUrl, files), { method: 'PUT', headers: { ...H, ...ticket.headers }, body: bytes });
  return (await (await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers: H })).json()).data.file;
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
      const existing = await putInFiles(H, PICKED, readFileSync(join(PDFS, 'retail-product-sheet.pdf')));
      check('a PDF is in Files before the console opens', existing?.scan?.status === 'clean', existing);

      const videos = mkdtempSync(join(tmpdir(), 'uc-129-video-'));
      const recording = Date.now();
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, recordVideo: { dir: videos, size: { width: 1440, height: 900 } } });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      const started = Date.now();
      await page.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: 'New knowledge base' }).click({ timeout: 120_000 });
      const create = page.getByRole('dialog', { name: 'New knowledge base' });
      await create.locator('#kb-name').fill(NAME);
      await create.locator('#kb-desc').fill('Branch procedures.');
      const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
      await create.getByTestId('kb-create').click();
      const kbId = (await (await made).json()).data.id;
      await page.waitForURL(`**/knowledge/${kbId}**`, { timeout: 60_000 });
      await page.getByRole('tab', { name: /^Sources/ }).waitFor({ timeout: 60_000 });
      const tabs = await page.getByRole('tab').allInnerTexts();
      // Documents is the first tab even on an empty base, where the drop zone is the first thing to do.
      check('an empty base opens on its Documents tab', tabs[0]?.startsWith('Documents') ?? false, tabs);

      await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=sources`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('kb-add-source').first().click({ timeout: 120_000 });
      await page.getByTestId('kb-add-files').click();
      const dialog = page.getByRole('dialog', { name: 'Upload files' });
      const ticketed = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${files}/v1/files/uploads`, { timeout: 60_000 }));
      await dialog.locator('input[type="file"]').first().setInputFiles([{ name: UPLOADED, mimeType: 'application/pdf', buffer: readFileSync(join(PDFS, UPLOADED)) }]);
      const ticket = await ticketed;
      check('the upload goes to files-service first', ticket?.status() === 201, ticket?.status());
      const ready = await dialog.getByRole('button', { name: 'Add 1 file' }).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      if (!ready) throw new Error(`upload not ready: ${await dialog.getByTestId('add-documents-upload').innerText()}`);

      // Files stores one copy of identical bytes per team, so the file may carry an earlier upload's name.
      await dialog.getByRole('button', { name: 'Pick from Files' }).click();
      await page.getByPlaceholder("Search your team's files by name…").fill(existing.name);
      await page.getByRole('option', { name: new RegExp(`^${existing.name.replace('.', '\\.')}`) }).first().click({ timeout: 30_000 });
      await page.keyboard.press('Escape');
      await dialog.getByRole('button', { name: 'Add 2 files' }).waitFor({ timeout: 30_000 });
      await page.waitForTimeout(800);
      const clipMs = Date.now() - started;
      await shootBothWidths(page, 'knowledge', 'uc-129-add-documents', async () => page.waitForTimeout(600));
      await page.setViewportSize({ width: 1440, height: 1000 });
      const added = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${kb}/v1/knowledge-bases/${kbId}/documents`, { timeout: 120_000 }));
      await dialog.getByRole('button', { name: 'Add 2 files' }).click({ timeout: 30_000 });
      const res = await added;
      const body = res ? (await res.json()).data : undefined;
      const sent = res ? JSON.parse(res.request().postData() ?? '{}').fileIds : [];
      if (body?.run) body.run = await untilEnded(body.run, readRun(kb, H));
      check('one call adds the upload and the picked file, and both index', res?.status() === 200 && sent?.length === 2 && sent.includes(existing.id) && body?.run?.counts?.upserted === 2, { status: res?.status(), sent, counts: body?.run?.counts });

      // Uploaded files are listed under Documents; Sources lists only what keeps feeding the base, and links there.
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('kb-sources-uploads').getByRole('link').click({ timeout: 60_000 }).catch(() => undefined);
      const row = await page.getByRole('row', { name: new RegExp(`${existing.name.replace('.', '\\.')}.*Uploaded`) }).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const src = (await (await fetch(`${kb}/v1/sources/${body?.sourceId}`, { headers: H })).json()).data;
      check('after a reload Sources links to the uploaded documents, and their source is active with two indexed items', row && src?.status === 'active' && src?.itemsIndexed === 2, { row, status: src?.status, itemsIndexed: src?.itemsIndexed });
      check('the source counts its two items, not their pieces', src?.itemCount === 2, { itemCount: src?.itemCount });

      const refs = await Promise.all(sent.map(async (id) => (await (await fetch(`${files}/v1/files/${id}`, { headers: H })).json()).data?.references ?? []));
      check('Files keeps both files: each is referenced by the source', refs.every((r) => r.some((x) => x.type === "source" && x.id === body?.sourceId)), refs);
      // A file that cannot be read says why in its row, whole, at both widths: wrapped on a desktop, under the title on a
      // phone, where the Status column sits off screen behind the table's sideways scroll.
      const damaged = await putInFiles(H, `damaged-${TAG}.pdf`, Buffer.from(`%PDF-1.4\n${'not a pdf '.repeat(60)}${TAG}`));
      const broken = await fetch(`${kb}/v1/knowledge-bases/${kbId}/documents`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ fileIds: [damaged.id] }) });
      await untilEnded((await broken.json()).data?.run, readRun(kb, H));
      const REASON = 'The file is damaged or is not the kind of file it says it is, so it could not be read.';
      const readable = (width) => page.evaluate(({ reason, width }) => {
        const shown = [...document.querySelectorAll('td *')].filter((el) => el.textContent === reason && el.children.length === 0 && el.getBoundingClientRect().width > 0);
        const seen = shown.map((el) => {
          const r = el.getBoundingClientRect();
          const cell = el.closest('td').getBoundingClientRect();
          const whole = el.scrollWidth <= el.clientWidth + 1 && r.left >= cell.left - 1 && r.right <= cell.right + 1 && r.bottom <= cell.bottom + 1 && r.left >= 0 && r.right <= width;
          return { whole, el: [Math.round(r.left), Math.round(r.right), Math.round(r.bottom), el.scrollWidth, el.clientWidth], cell: [Math.round(cell.left), Math.round(cell.right), Math.round(cell.bottom)] };
        });
        return { ok: seen.some((x) => x.whole), seen };
      }, { reason: REASON, width });
      let seen;
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 900 });
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Failed', { exact: true }).first().waitFor({ timeout: 60_000 }).catch(() => undefined);
        await page.waitForTimeout(500);
        check(`a damaged file's reason is shown whole at ${width} without sideways scroll`, (seen = await readable(width)).ok, seen);
      }
      check('no page errors', errors.length === 0, errors);
      await context.close();
      videoToGif(videos, 'knowledge', 'uc-129-add-documents', started - recording, clipMs);
      rmSync(videos, { recursive: true, force: true });
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
