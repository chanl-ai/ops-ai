// uc-993 one document reads the same in the side sheet and on its own page, ui layer:
// docs/usecases/kb-service/open-one-document-in-the-sheet.md. A good PDF and a damaged PDF are added through the API;
// the console opens each in the sheet and on the page and the two are compared.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { FILES_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const PDFS = join(ROOT, 'services/kb-service/seed/pdfs');
const GONE = 'This document was not found. It may have been deleted, or belong to another team. Go back and choose another.';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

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
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const good = await putInFiles(H, `retail-sheet-${TAG}.pdf`, readFileSync(join(PDFS, 'retail-product-sheet.pdf')));
      const bad = await putInFiles(H, `damaged-${TAG}.pdf`, Buffer.from(`%PDF-1.4\n${'not a pdf '.repeat(60)}${TAG}`));
      const base = (await (await fetch(`${kb}/v1/knowledge-bases`, { method: 'POST', headers: H, body: JSON.stringify({ name: `Opened twice ${TAG}`, owner: JAMES }) })).json()).data;
      await fetch(`${kb}/v1/knowledge-bases/${base.id}/documents`, { method: 'POST', headers: H, body: JSON.stringify({ fileIds: [good.id, bad.id] }) });
      const docs = async () => {
        const d = (await (await fetch(`${kb}/v1/knowledge-bases/${base.id}/documents`, { headers: H })).json()).data;
        return Array.isArray(d) ? d : (d?.data ?? d?.items ?? []);
      };
      let rows = [];
      for (let i = 0; i < 60 && !(rows.length === 2 && rows.every((r) => ['indexed', 'failed'].includes(r.status))); i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        rows = await docs();
      }
      const okRow = rows.find((r) => r.status === 'indexed');
      const badRow = rows.find((r) => r.status === 'failed');
      check('a readable and a failed document exist before the console opens', Boolean(okRow && badRow), rows.map((r) => [r.title, r.status]));

      const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      const noticeText = async () => (await page.getByTestId('document-notices').first().innerText({ timeout: 30_000 }).catch(() => '')).replace(/\s+/g, ' ').trim();
      const sheetOf = async (id) => {
        await page.goto(`${consoleUrl}/data/knowledge/${base.id}?tab=documents&doc=${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      };
      const onPage = (id) => page.goto(`${consoleUrl}/data/knowledge/documents/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });

      // 1 the failed notice reads the same in both views
      await sheetOf(badRow.id);
      const inSheet = await noticeText();
      // A sheet opened by clicking a row keeps Tab inside it; focus left on the row would walk the page behind first.
      await page.goto(`${consoleUrl}/data/knowledge/${base.id}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('row').filter({ hasText: `damaged-${TAG}` }).first().click({ timeout: 30_000 });
      await page.getByTestId('detail-sheet-title').waitFor({ timeout: 30_000 });
      await page.keyboard.press('Tab');
      const tabbedInto = await page.evaluate(() => Boolean(document.activeElement?.closest('[role="dialog"]')));
      check('1b the first Tab after a row opens the sheet stays inside the sheet', tabbedInto, 'focus went to the page behind');
      await onPage(badRow.id);
      const inPage = await noticeText();
      const failedPage = (await page.locator('main').innerText()).replace(/\s+/g, ' ');
      check('1c a failed document is not also called still being read, and has no v0', !/still being read/i.test(failedPage) && !/\bv0\b/.test(failedPage), failedPage.slice(0, 300));
      check('1 the sheet and the page say the same about a failed document', inSheet !== '' && inSheet === inPage, { inSheet, inPage });

      // 2 the same text
      await sheetOf(okRow.id);
      // The sheet opens on the original; the text read from it is on the Chunks tab.
      await page.getByRole('tab', { name: /^Chunks/ }).click({ timeout: 30_000 }).catch(() => undefined);
      await page.getByTestId('item-pieces').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const firstPiece = (await page.getByTestId('item-pieces').locator('li').first().innerText().catch(() => '')).replace(/\s+/g, ' ');
      const sheetWords = firstPiece.split(' ').filter((w) => /^[A-Za-z]{4,}$/.test(w)).slice(0, 3).join(' ');
      await onPage(okRow.id);
      await page.getByText(sheetWords.split(' ')[0], { exact: false }).first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      const pageText = (await page.locator('main').innerText()).replace(/\s+/g, ' ');
      check('2 the first words of the text are the same in both', sheetWords.length > 3 && pageText.includes(sheetWords.split(' ')[0]), { sheetWords });

      // 3 page 1 within 3 seconds
      const started = Date.now();
      await onPage(okRow.id);
      await page.getByTestId('viewer-page-1').waitFor({ timeout: 30_000 });
      const took = Date.now() - started;
      check('3 page 1 is drawn within 3 seconds', took <= 3000, `${took} ms`);

      // 4 a document that is not there reads as one plain sentence
      // Only the item is asked for, and the state names that 404 so a walk does not count it as a console error.
      const missing = [];
      const on404 = (r) => r.status() === 404 && missing.push(new URL(r.url()).pathname);
      page.on('response', on404);
      await page.goto(`${consoleUrl}/data/knowledge/documents/itm_missing_${TAG}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const refused = (await page.getByTestId('document-refused').innerText({ timeout: 30_000 }).catch(() => '')).trim();
      await page.waitForTimeout(1500);
      page.off('response', on404);
      const named = await page.getByTestId('document-refused').getAttribute('data-not-found').catch(() => null);
      check('4 a document that is not there says one plain sentence, after one 404 that the state names', refused === GONE && missing.length === 1 && !!named && missing[0].endsWith(named), { refused, missing, named });

      // 5 the switch at 390
      await page.setViewportSize({ width: 390, height: 844 });
      await onPage(okRow.id);
      const switcher = page.getByTestId('document-switch');
      await switcher.waitFor({ timeout: 30_000 });
      const tabs = await switcher.getByRole('tab').allInnerTexts();
      await switcher.getByRole('tab', { name: 'Original' }).click();
      const shown = await page.getByTestId('viewer-page-1').waitFor({ state: 'visible', timeout: 30_000 }).then(() => true, () => false);
      check('5 at 390 wide a Text and Original switch shows one pane at a time', tabs.join('|') === 'Text|Original' && shown, { tabs, shown });

      // 6 retry on a failed document
      await page.setViewportSize({ width: 1440, height: 900 });
      await onPage(badRow.id);
      const retry = page.getByTestId('document-retry').first();
      await retry.waitFor({ timeout: 30_000 });
      const synced = page.waitForResponse((r) => r.request().method() === 'POST' && /\/sources\/[^/]+\/sync/.test(r.url()), { timeout: 30_000 }).then((r) => r.status(), () => 0);
      await retry.click();
      const status = await synced;
      check('6 Retry on a failed document syncs its source', status >= 200 && status < 300, status);
      // 8 the owner dialog says what an owner does, and Verify asks for a review date and repeats the one it saved
      await sheetOf(okRow.id);
      await page.getByTestId('document-more').click({ timeout: 30_000 });
      await page.getByTestId('document-set-owner').click({ timeout: 30_000 });
      const ownerDialog = page.getByRole('dialog').filter({ hasText: 'Save owner' });
      const ownerSays = (await ownerDialog.innerText({ timeout: 30_000 })).replace(/\s+/g, ' ');
      check('8 the owner dialog says the owner answers for what the document says', ownerSays.includes('The owner answers for what this document says.'), ownerSays);
      await ownerDialog.getByRole('button', { name: 'Cancel' }).click();
      await page.getByTestId('document-verify').click({ timeout: 30_000 });
      await page.getByLabel('Review date').fill('2031-03-14');
      await page.getByTestId('document-verify-confirm').click({ timeout: 30_000 });
      const toast = page.locator('[data-sonner-toast]').filter({ hasText: /Review due/ });
      const toastSays = (await toast.innerText({ timeout: 30_000 }).catch(() => '')).replace(/\s+/g, ' ');
      check('8b Verify saves the review date it was given and says it', toastSays.includes('2031'), toastSays);

      // 7 a view-only member sees no Verify, Set owner or Delete in the sheet
      const viewerPage = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
      viewerPage.on('pageerror', (e) => errors.push(`viewer: ${e.message}`));
      await viewerPage.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await viewerPage.getByLabel('Email').fill('r.menon@harborpine.example');
      await viewerPage.getByLabel('Password').fill('northfield-demo');
      await viewerPage.getByRole('button', { name: /^Sign in/ }).first().click();
      await viewerPage.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      await viewerPage.goto(`${consoleUrl}/data/knowledge/${base.id}?tab=documents&doc=${okRow.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const opened = await viewerPage.getByRole('link', { name: 'Open document' }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      // Set owner and Delete sit in the More menu, so it is opened before they are counted.
      await viewerPage.getByTestId('document-more').click({ timeout: 30_000 });
      await viewerPage.getByRole('menu').waitFor({ timeout: 30_000 });
      const edits = (await viewerPage.getByTestId('document-verify').count()) + (await viewerPage.getByTestId('document-set-owner').count()) + (await viewerPage.getByTestId('document-delete').count());
      check('7 a view-only member sees the sheet without Verify, Set owner or Delete', opened && edits === 0, { opened, edits });

      // 8 at 1440 the text and the original sit side by side, for an admin and a member; the member gets the switch at 390
      const sideBySide = async (p) => {
        await p.goto(`${consoleUrl}/data/knowledge/documents/${okRow.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await p.getByTestId('viewer-page-1').waitFor({ timeout: 30_000 }).catch(() => undefined);
        const text = await p.getByTestId('document-text').boundingBox({ timeout: 30_000 }).catch(() => null);
        const original = await p.getByTestId('document-viewer').boundingBox({ timeout: 30_000 }).catch(() => null);
        const apart = !!text && !!original && (text.x + text.width <= original.x + 1 || original.x + original.width <= text.x + 1);
        return { beside: apart && Math.abs(text.y - original.y) < 200, text, original };
      };
      const adminSide = await sideBySide(page);
      const memberSide = await sideBySide(viewerPage);
      await viewerPage.setViewportSize({ width: 390, height: 844 });
      await viewerPage.goto(`${consoleUrl}/data/knowledge/documents/${okRow.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await viewerPage.getByTestId('document-switch').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const memberSwitch = await viewerPage.getByTestId('document-switch').getByRole('tab').allInnerTexts().catch(() => []);
      check('8 at 1440 the original sits beside the text for an admin and a member, and a member sees the switch at 390', adminSide.beside && memberSide.beside && memberSwitch.join('|') === 'Text|Original', { adminSide, memberSide, memberSwitch });
      check('no page errors', errors.length === 0, errors);
      await context.close();
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
