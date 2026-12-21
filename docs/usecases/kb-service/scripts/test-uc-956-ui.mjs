// uc-956 open a document beside the text read from it, ui layer: docs/usecases/kb-service/open-a-document-beside-the-text.md, story S6 (steps 7-8).
// Signed in as James on the demo stack: a pushed two-paragraph PDF opens beside its text; a paragraph lights its lines on the page and a line selects its paragraph.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { KB_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

// A one-page PDF in its text layer: a title and two paragraphs of two lines each, written by hand so no library is needed.
function pdf(
  lines = [
    ['F2', 18, 720, 'Claims intake review'],
    ['F1', 11, 690, 'The event queue went live in three regions on 14 October.'],
    ['F1', 11, 676, 'Photo uploads after storms no longer stall the adjusters.'],
    ['F1', 11, 640, 'Omar Haddad is on call for the Intake service.'],
    ['F1', 11, 626, 'Page him if the queue is more than fifteen minutes behind.'],
  ],
  nextLines = [['F1', 11, 720, 'Replay after an outage is tested every quarter.']],
) {
  const draw = (ls) => ls.map(([f, s, y, t]) => `BT /${f} ${s} Tf 72 ${y} Td (${t}) Tj ET`).join('\n');
  const text = draw(lines);
  const next = draw(nextLines);
  const objs = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R 7 0 R] /Count 2 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>',
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 8 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${next.length} >>\nstream\n${next}\nendstream`,
  ];
  let out = '%PDF-1.4\n';
  const at = [];
  objs.forEach((o, i) => { at.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, '0')} 00000 n \n`).join('')}`;
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const post = async (path, body) => (await (await fetch(`${kb}${path}`, { method: 'POST', headers: H, body: JSON.stringify(body) })).json()).data;
      const base = await post('/v1/knowledge-bases', { name: `Claims intake ${TAG}`, owner: JAMES });
      const src = await post('/v1/sources', { type: 'push', name: `Project files ${TAG}`, kbIds: [base.id] });
      const { item } = await post(`/v1/sources/${src.id}/items`, { name: 'review.pdf', content: pdf().toString('base64'), mime: 'application/pdf' });

      const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      await page.goto(`${consoleUrl}/data/knowledge/documents/${item.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const paragraphs = page.getByTestId('document-text').locator('[data-block]');
      await paragraphs.first().waitFor({ timeout: 120_000 });
      await page.getByTestId('viewer-page-1').waitFor({ timeout: 120_000 });
      const first = await paragraphs.first().getAttribute('data-block');
      await paragraphs.first().click();
      const lit = page.locator(`[data-box-key="${first}"][data-selected="true"]`);
      check('7 choosing a paragraph presses it and lights each of its lines on the page', (await paragraphs.first().getAttribute('aria-pressed')) === 'true' && (await lit.count()) >= 2, { block: first, lit: await lit.count() });

      const second = await paragraphs.nth(1).getAttribute('data-block');
      await page.locator(`[data-box-key="${second}"]`).first().click();
      check('8 choosing a line on the page presses its paragraph', (await paragraphs.nth(1).getAttribute('aria-pressed')) === 'true' && (await paragraphs.first().getAttribute('aria-pressed')) === 'false', { second });

      await page.getByTestId('document-page-next').click();
      await page.getByTestId('document-text').getByText('Replay after an outage').waitFor({ timeout: 60_000 });
      // Page 2 is drawn after the stepper turns to it, and the original shows it; a wait here keeps a later shot from an empty place.
      const drawnSecond = await page.getByTestId('viewer-page-2').locator('img').waitFor({ timeout: 120_000 }).then(() => true, () => false);
      const gone = await page.getByTestId('document-text').getByText('The event queue went live').count();
      check('10 turning to page 2 shows page 2 and only its paragraph, and its page is drawn', (await page.getByText('Page 2 of 2').count()) === 1 && gone === 0 && drawnSecond, { url: page.url(), gone, drawnSecond });

      // 10b a paragraph that runs over the page break is one paragraph: the same block on both pages, lit on each
      const { item: broken } = await post(`/v1/sources/${src.id}/items`, {
        name: 'handover.pdf',
        content: pdf(
          [['F2', 18, 720, 'Storm handover'], ['F1', 11, 690, 'Adjusters on the night shift hand open storm claims to the'], ['F1', 11, 676, 'morning team with the photos, the policy number and the']],
          [['F1', 11, 720, 'last call notes, so nobody phones the customer twice.']],
        ).toString('base64'),
        mime: 'application/pdf',
      });
      await page.goto(`${consoleUrl}/data/knowledge/documents/${broken.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const across = page.getByTestId('document-text').locator('[data-block]').filter({ hasText: 'night shift' }).first();
      await across.waitFor({ timeout: 120_000 });
      await page.getByTestId('viewer-page-1').waitFor({ timeout: 120_000 });
      const key = await across.getAttribute('data-block');
      await across.click();
      const litFirst = await page.getByTestId('viewer-page-1').locator(`[data-box-key="${key}"][data-selected="true"]`).count();
      await page.getByTestId('document-page-next').click();
      await page.getByTestId('viewer-page-2').locator('img').waitFor({ timeout: 120_000 }).catch(() => undefined);
      const onSecond = page.getByTestId('document-text').locator(`[data-block="${key}"]`);
      const sameOnSecond = await onSecond.count();
      if (sameOnSecond && (await onSecond.first().getAttribute('aria-pressed')) !== 'true') await onSecond.first().click();
      const litSecond = await page.getByTestId('viewer-page-2').locator(`[data-box-key="${key}"][data-selected="true"]`).count();
      check('10b a paragraph over a page break is one block on both pages and lights its lines on each', litFirst >= 2 && sameOnSecond === 1 && litSecond >= 1, { key, litFirst, sameOnSecond, litSecond });

      await shootBothWidths(page, 'knowledge', 'uc-956-document-view', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/documents/${item.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const narrow = (page.viewportSize()?.width ?? 1440) < 768;
        // At phone width the original opens first and the text is behind the Text tab.
        if (narrow) await page.getByTestId('document-switch').getByRole('tab', { name: 'Text' }).click();
        await paragraphs.first().waitFor({ timeout: 120_000 });
        if (narrow) await page.getByTestId('document-switch').getByRole('tab', { name: 'Original' }).click();
        await page.getByTestId('viewer-page-1').locator('img').waitFor({ timeout: 120_000 });
        if (!narrow) {
          await paragraphs.first().click();
          await page.getByTestId('viewer-page-1').scrollIntoViewIfNeeded();
        }
      });
      // At phone width the original used to sit behind a tab, so a PDF, markdown, CSV or picture opened with no viewer on screen.
      // Each type's viewer must be there on open, inside the 390 wide screen, with no tab tapped.
      const phone = await (await browser.newContext({ viewport: { width: 390, height: 844 } })).newPage();
      phone.on('pageerror', (e) => errors.push(e.message));
      await phone.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await phone.getByLabel('Email').fill(JAMES);
      await phone.getByLabel('Password').fill('northfield-demo');
      await phone.getByRole('button', { name: /^Sign in/ }).first().click();
      await phone.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      const more = [
        ['md', 'notes.md', 'text/markdown', Buffer.from('# Branch notes\n\n- Weekdays 9 to 5\n'), 'document-text-view'],
        ['csv', 'rows.csv', 'text/csv', Buffer.from('Branch,Hours\nNorth,"9 to 5, weekdays"\n'), 'document-csv-view'],
        ['png', 'photo.png', 'image/png', readFileSync(join(ROOT, 'docs/console/approved/channels/activity-400.png')), 'viewer-page-1'],
      ];
      const phoneItems = [['pdf', item.id, 'viewer-page-1']];
      for (const [key, name, mime, bytes, testid] of more) phoneItems.push([key, (await post(`/v1/sources/${src.id}/items`, { name, content: bytes.toString('base64'), mime })).item.id, testid]);
      for (const [key, id, testid] of phoneItems) {
        await phone.goto(`${consoleUrl}/data/knowledge/documents/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const viewer = phone.getByTestId(testid).first();
        const drawn = await viewer.waitFor({ state: 'visible', timeout: 120_000 }).then(() => true, () => false);
        const box = drawn ? await viewer.boundingBox() : null;
        check(`11 at 390 wide the ${key} opens with its viewer on screen and no tab tapped`, drawn && !!box && box.x >= 0 && box.x + box.width <= 391, { key, drawn, box });
      }
      check('no page errors', errors.length === 0, errors);
      await context.close();
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
