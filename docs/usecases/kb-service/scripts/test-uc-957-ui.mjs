// uc-957 open a deck or Word file as pages, ui layer: docs/usecases/kb-service/open-a-deck-or-word-file-as-pages.md, story S6 (steps 6-7).
// A pushed three-slide deck opens as its drawn slides beside its text; slide 2, only a picture, is described by a model, and choosing that description lights the whole slide. As an admin and as a viewer, at 1440 and 390.
// Needs the converter worker (make converter-up); documents-service is pointed at it through OPS_DOCUMENTS_CONVERTER_URL.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { KB_PORT, MODELS_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

process.env.OPS_DOCUMENTS_CONVERTER_URL ??= `http://127.0.0.1:${8780 + Number(process.env.OPS_PORT_OFFSET || 0)}`;
const worker = process.env.OPS_DOCUMENTS_CONVERTER_URL;
const up = await fetch(`${worker}/health`).then((r) => r.ok, () => false);
if (!up) {
  console.log(`FAIL the converter worker is not answering at ${worker}: run make converter-up first`);
  process.exit(1);
}

// A one-page PDF in its text layer with twenty short paragraphs, so its text runs below the fold of the text pane.
function longPdf() {
  const said = Array.from({ length: 20 }, (_, n) => `Step ${n + 1}: the night adjuster checks claim batch ${n + 1} before the handover.`);
  const text = said.map((t, n) => `BT /F1 11 Tf 72 ${760 - n * 34} Td (${t}) Tj ET`).join('\n');
  const objs = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  let out = '%PDF-1.4\n';
  const at = [];
  objs.forEach((o, i) => { at.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, '0')} 00000 n \n`).join('')}`;
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}

const kb = `http://127.0.0.1:${KB_PORT}`;
const BUILDER = 'j.richardson@harborpine.example';
const PEOPLE = { admin: 'p.shah@harborpine.example', viewer: 'r.menon@harborpine.example' };
const signedIn = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data;
const TAG = Math.random().toString(36).slice(2, 6);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

// The api layer's deck (python-pptx), so every layer opens the same file.
const here = dirname(fileURLToPath(import.meta.url));
const deck = execFileSync('uv', ['run', '--quiet', 'python', '-c', `import base64, importlib.util, sys
s = importlib.util.spec_from_file_location("a", sys.argv[1]); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(base64.b64encode(m.deck()).decode())`, join(here, 'test-uc-957-api.py')], { cwd: join(here, '../../../../services/documents-service'), env: { ...process.env, PYTHONPATH: join(here, '../../lib') }, maxBuffer: 1 << 24 }).toString().trim();

async function signIn(page, consoleUrl, email) {
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      // The extract alias may see pictures, and the team sends page pictures to a model (a platform admin's switch).
      const platformAdmin = await signedIn('w.kamau@harborpine.example');
      // An alias names the account's own connection (never the install's shared one); both are an account admin's.
      const A = { Authorization: `Bearer ${platformAdmin.token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const fake = `http://127.0.0.1:${process.env.OPS_USECASE_FAKE_OPENAI_PORT ?? 8795}/v1`;
      const connection = await fetch(`http://127.0.0.1:${MODELS_PORT}/v1/models/providers`, { method: 'POST', headers: A, body: JSON.stringify({ name: 'uc957-fake', type: 'openai-compatible', baseUrl: fake }) });
      const connectionId = (await connection.json()).data?.id;
      const alias = await fetch(`http://127.0.0.1:${MODELS_PORT}/v1/models/aliases`, { method: 'POST', headers: A, body: JSON.stringify({ name: 'extract', providerId: connectionId, modelId: 'default', images: true, clearedSensitivity: 'confidential', inputPerMillion: '1.25', outputPerMillion: '10' }) });
      check('the extract alias reaches the fake model', alias.status === 201, await alias.text());
      const policy = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/pageImages`, { method: 'PUT', headers: { Authorization: `Bearer ${platformAdmin.token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' }, body: JSON.stringify({ value: true }) });
      check('the team sends page pictures to a model', policy.status === 200, await policy.text());
      const H = { Authorization: `Bearer ${await tokenFor(BUILDER)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const post = async (path, body) => (await (await fetch(`${kb}${path}`, { method: 'POST', headers: H, body: JSON.stringify(body) })).json()).data;
      const base = await post('/v1/knowledge-bases', { name: `Claims intake ${TAG}`, owner: BUILDER });
      const src = await post('/v1/sources', { type: 'push', name: `Project files ${TAG}`, kbIds: [base.id] });
      const mime = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
      const { item } = await post(`/v1/sources/${src.id}/items`, { name: 'project-update.pptx', content: deck, mime });
      const scan = readFileSync(join(here, '../../../../packages/ops_ingest/tests/fixtures/scanned.pdf')).toString('base64');
      const { item: scanned } = await post(`/v1/sources/${src.id}/items`, { name: 'site-scan.pdf', content: scan, mime: 'application/pdf' });
      const { item: plain } = await post(`/v1/sources/${src.id}/items`, { name: 'change-log.md', content: Buffer.from('# Change log\n\nThe queue moved to three regions.\n\nReplay is tested every quarter.\n').toString('base64'), mime: 'text/markdown' });

      const { item: long } = await post(`/v1/sources/${src.id}/items`, { name: 'night-checks.pdf', content: longPdf().toString('base64'), mime: 'application/pdf' });

      // The owner approves the source's AI steps once every file is read, so the rebuild that writes the cards runs.
      for (const doc of [item, scanned, plain, long]) {
        for (let n = 0; n < 90; n++) {
          const status = (await (await fetch(`${kb}/v1/items/${doc.id}`, { headers: H })).json()).data?.status;
          if (status === 'indexed' || status === 'failed') break;
          await new Promise((r) => setTimeout(r, 2000));
        }
      }
      // The owner approves the source's AI steps, so the deck's card is written before the people open it.
      await fetch(`${kb}/v1/sources/${src.id}`, { method: 'PATCH', headers: H, body: JSON.stringify({ ingest: { strategies: ['structure', 'faq', 'card'], model: 'extract' } }) });
      await fetch(`${kb}/v1/sources/${src.id}/ai-approval`, { method: 'POST', headers: H, body: JSON.stringify({ decision: 'approve' }) });
      let written = 'none';
      for (let n = 0; n < 90 && written !== 'done'; n++) {
        written = (await (await fetch(`${kb}/v1/items/${item.id}/card`, { headers: H })).json()).data?.status;
        if (written !== 'done') await new Promise((r) => setTimeout(r, 2000));
      }
      check('12 the deck has a written card before it is opened', written === 'done', { written });

      for (const [role, email] of Object.entries(PEOPLE)) {
        const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
        const page = await context.newPage();
        page.on('pageerror', (e) => errors.push(`${role}: ${e.message}`));
        await signIn(page, consoleUrl, email);
        const open = async () => {
          await page.goto(`${consoleUrl}/data/knowledge/documents/${item.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const narrow = (page.viewportSize()?.width ?? 1440) < 768;
          const tab = (name) => page.getByTestId('document-switch').getByRole('tab', { name });
          // At phone width a drawn original opens first and the text is behind the Text tab.
          if (narrow) await tab('Text').click();
          await page.getByTestId('document-text').locator('[data-block]').first().waitFor({ timeout: 180_000 });
          if (narrow) await tab('Original').click();
          await page.getByTestId('viewer-page-1').locator('img').waitFor({ timeout: 120_000 });
          if (narrow) await tab('Text').click();
        };
        await open();
        check(`6 as ${role}, the deck opens as its drawn slides`, (await page.getByText('Page 1 of 3').count()) === 1, { url: page.url() });
        await page.getByTestId('document-page-next').click();
        await page.getByText('Page 2 of 3').waitFor({ timeout: 60_000 });
        const described = page.getByTestId('document-text').locator('[data-block]').filter({ hasText: 'Mobile app sends work' });
        await described.first().waitFor({ timeout: 120_000 });
        const key = await described.first().getAttribute('data-block');
        await described.first().click();
        const lit = page.locator(`[data-box-key="${key}"][data-selected="true"]`);
        const box = await lit.first().evaluate((el) => ({ w: el.style.width, h: el.style.height })).catch(() => null);
        const byModel = await page.getByTestId('document-read-by').getByText('A model').count();
        check(`7 as ${role}, slide 2 is described by a model, and choosing the description lights the whole slide`, byModel === 1 && (await described.first().getAttribute('aria-pressed')) === 'true' && (await lit.count()) === 1 && box?.w === '100%' && box?.h === '100%', { key, box, byModel });
        await shootBothWidths(page, 'knowledge', `uc-957-deck-${role}`, async () => {
          await open();
          // At phone width the original and its page stepper are behind the Text and Original switch.
          const narrow = (page.viewportSize()?.width ?? 1440) < 768;
          const tab = (name) => page.getByTestId('document-switch').getByRole('tab', { name });
          if (narrow) await tab('Original').click();
          await page.getByTestId('document-page-next').click();
          if (narrow) await tab('Text').click();
          await described.first().waitFor({ timeout: 60_000 });
          await described.first().click();
          if (narrow) await tab('Original').click();
          // The page is drawn after the stepper turns to it; a shot taken before shows an empty place, not the slide.
          await page.getByTestId('viewer-page-2').locator('img').waitFor({ timeout: 120_000 });
          await page.getByTestId('viewer-page-2').scrollIntoViewIfNeeded();
        });
        // 8 the keyboard and the address, at desktop width
        await page.setViewportSize({ width: 1440, height: 900 });
        await open();
        await page.getByText('Page 1 of 3').waitFor({ timeout: 60_000 });
        await page.locator('body').click({ position: { x: 5, y: 5 } });
        await page.keyboard.press('ArrowRight');
        await page.getByText('Page 2 of 3').waitFor({ timeout: 30_000 });
        await page.waitForURL(/page=2/, { timeout: 15_000 }).catch(() => {});
        const afterArrow = page.url();
        await page.keyboard.press('PageDown');
        await page.getByText('Page 3 of 3').waitFor({ timeout: 30_000 });
        await page.keyboard.press('ArrowLeft');
        await page.getByText('Page 2 of 3').waitFor({ timeout: 30_000 });
        await page.waitForURL(/page=2/, { timeout: 15_000 }).catch(() => {});
        check(`8 as ${role}, the arrow keys and Page Down turn the pages and the address names the page`, afterArrow.includes('page=2') && page.url().includes('page=2'), { afterArrow, url: page.url() });
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.getByText('Page 2 of 3').waitFor({ timeout: 60_000 });
        check(`9 as ${role}, a reload of a stepped page opens the same page`, (await page.getByText('Page 2 of 3').count()) === 1, { url: page.url() });
        // 10 the phone: both buttons are 44 px square, 8 px apart, in the lower third, 34 px above the bottom edge
        await page.setViewportSize({ width: 390, height: 844 });
        await page.getByTestId('document-stepper-floating').getByTestId('document-page-previous').waitFor({ timeout: 30_000 });
        await page.getByTestId('document-stepper-floating').getByTestId('document-page-next').waitFor({ timeout: 30_000 });
        const previous = await page.getByTestId('document-page-previous').boundingBox();
        const next = await page.getByTestId('document-page-next').boundingBox();
        const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
        const gap = next && previous ? next.x - (previous.x + previous.width) : -1;
        check(`10 as ${role}, the phone stepper buttons are 44 px square, 8 px apart, in the lower third, 34 px clear of the bottom`, !!previous && !!next && previous.width >= 44 && previous.height >= 44 && next.width >= 44 && next.height >= 44 && gap >= 8 && next.y >= 563 && 844 - (next.y + next.height) >= 34 && !sideways, { previous, next, gap, sideways });
        // 11 the Text tab has the stepper too,
        await page.getByTestId('document-switch').getByRole('tab', { name: 'Text' }).click();
        check(`11 as ${role}, the Text tab at phone width has Next page`, (await page.getByTestId('document-page-next').count()) === 1, {});
        // 13 a scanned page has text a model read from its picture, and the page says a model read it,
        await page.goto(`${consoleUrl}/data/knowledge/documents/${scanned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const scanBlocks = page.getByTestId('document-text').locator('[data-block]');
        // A drawn original opens first at phone width; the text is behind the Text tab.
        if ((page.viewportSize()?.width ?? 1440) < 768) await page.getByTestId('document-switch').getByRole('tab', { name: 'Text' }).click({ timeout: 60_000 });
        await scanBlocks.first().waitFor({ timeout: 180_000 });
        const readBy = ((await page.getByTestId('document-read-by').textContent().catch(() => '')) ?? '').trim();
        check(`13 as ${role}, a scanned page is read from its picture and marked as read by a model`, (await scanBlocks.count()) > 0 && /model/i.test(readBy), { readBy, blocks: await scanBlocks.count() });
        // 14 choosing a paragraph lights its lines on the page, and choosing the lines selects the paragraph,
        await page.setViewportSize({ width: 1440, height: 900 });
        const first = scanBlocks.first();
        const blockKey = await first.getAttribute('data-block');
        await first.click();
        const lines = page.locator(`[data-box-key="${blockKey}"][data-selected="true"]`);
        await lines.first().waitFor({ timeout: 30_000 }).catch(() => {});
        const litLines = await lines.count();
        await first.click();
        await page.locator(`[data-box-key="${blockKey}"]`).first().click({ force: true }).catch(() => {});
        const back = (await first.getAttribute('aria-pressed')) === 'true';
        check(`14 as ${role}, choosing a paragraph lights its lines, and choosing the lines selects the paragraph`, litLines > 0 && back, { blockKey, litLines, back });
        // 14b choosing the last paragraph's lines on the original brings its text into the text pane, at 1440 and 390,
        const inPane = (key) => page.evaluate((k) => {
          const el = document.querySelector(`[data-testid="document-text"] [data-block="${k}"]`);
          if (!el) return { found: false };
          let pane = el.parentElement;
          while (pane && !(pane.scrollHeight > pane.clientHeight && /(auto|scroll)/.test(getComputedStyle(pane).overflowY))) pane = pane.parentElement;
          const r = el.getBoundingClientRect();
          const p = pane ? pane.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
          return { found: true, scrolls: !!pane, top: r.top, bottom: r.bottom, paneTop: p.top, paneBottom: p.bottom, inView: r.top >= p.top - 1 && r.top < p.bottom };
        }, key);
        await page.goto(`${consoleUrl}/data/knowledge/documents/${long.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const longBlocks = page.getByTestId('document-text').locator('[data-block]');
        await longBlocks.nth(1).waitFor({ timeout: 180_000 }).catch(() => {});
        await page.getByTestId('viewer-page-1').locator('img').waitFor({ timeout: 120_000 }).catch(() => {});
        const blocks = await longBlocks.count();
        const lastKey = await longBlocks.last().getAttribute('data-block');
        const below = await inPane(lastKey);
        await page.locator(`[data-box-key="${lastKey}"]`).first().click({ force: true }).catch(() => {});
        await page.waitForTimeout(800);
        const wide = { ...(await inPane(lastKey)), startedBelow: !below.inView };
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${consoleUrl}/data/knowledge/documents/${long.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('document-switch').getByRole('tab', { name: 'Original' }).click({ timeout: 60_000 }).catch(() => {});
        await page.locator(`[data-box-key="${lastKey}"]`).first().click({ force: true, timeout: 60_000 }).catch(() => {});
        await page.getByTestId('document-switch').getByRole('tab', { name: 'Text' }).click({ timeout: 60_000 }).catch(() => {});
        await page.getByTestId('document-text').locator(`[data-block="${lastKey}"]`).waitFor({ timeout: 60_000 }).catch(() => {});
        await page.waitForTimeout(800);
        const narrowPane = await inPane(lastKey);
        await page.setViewportSize({ width: 1440, height: 900 });
        check(`14b as ${role}, choosing the last paragraph on the original brings its text into view at 1440 and 390`, blocks >= 10 && wide.startedBelow && wide.inView && narrowPane.inView, { blocks, lastKey, wide, narrowPane });
        // 15 a document with no places on a page has no paragraph that acts as a button,
        await page.goto(`${consoleUrl}/data/knowledge/documents/${plain.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('document-text').locator('[data-block]').first().waitFor({ timeout: 180_000 });
        const idle = await page.getByTestId('document-text').locator('button[data-block]').count();
        check(`15 as ${role}, a document with no layout boxes has no paragraph that is a button`, idle === 0, { idle });
        // 16 choosing a chosen paragraph again clears it (Enter, then Space),
        await page.goto(`${consoleUrl}/data/knowledge/documents/${scanned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const one = page.getByTestId('document-text').locator('button[data-block]').first();
        await one.waitFor({ timeout: 180_000 });
        await one.focus();
        await page.keyboard.press('Enter');
        const on = (await one.getAttribute('aria-pressed')) === 'true';
        await page.keyboard.press('Space');
        const off = (await one.getAttribute('aria-pressed')) === 'false';
        check(`16 as ${role}, Space after Enter clears the selection`, on && off, { on, off });
        // 17 following a passage's link and coming Back returns to the Test sheet with the question kept; a visit by address, after
        // the sheet was open or after a passage was followed, starts with the sheet closed.
        // A citation opens its passage over the sheet; a passage of the list is the link that leaves for the document's page.
        const cite = page.getByTestId('pg-piece-link').first();
        const sheetCount = () => page.getByTestId('kb-test-sheet').count();
        const openWithQuestion = async () => {
          await page.goto(`${consoleUrl}/data/knowledge/${base.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await page.getByTestId('kb-test').click();
          await page.getByLabel('Question').fill('What was decided about the event queue?');
          await page.getByTestId('pg-ask').click();
          await page.getByTestId('pg-turn').first().waitFor({ timeout: 60_000 });
        };
        await openWithQuestion();
        await cite.click({ timeout: 60_000 });
        await page.waitForURL(/\/data\/knowledge\/documents\//, { timeout: 60_000 });
        // 17a the passage's paragraph is selected in the page's own text, with no sheet over the page hiding it.
        const marked = page.locator('[data-block][data-selected="true"], [data-block][aria-pressed="true"], [data-block] [aria-pressed="true"]').first();
        const selectedThere = await marked.waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const over = await page.getByRole('dialog').count();
        check(`17a as ${role}, a followed passage is selected in the document's own text with no sheet over it`, selectedThere && over === 0, { selected: selectedThere, sheets: over, url: page.url() });
        await page.goBack({ waitUntil: 'domcontentloaded' });
        await page.getByTestId('kb-test-sheet').waitFor({ timeout: 30_000 }).catch(() => {});
        const returned = { sheet: await sheetCount(), turns: await page.getByTestId('pg-turn').count() };
        check(`17 as ${role}, Back from a followed passage returns to the Test sheet with the question kept`, returned.sheet === 1 && returned.turns >= 1, returned);
        // 17b the sheet was open and the person leaves by address: coming to the base by address finds it closed,
        await page.goto(`${consoleUrl}/data/knowledge/documents/${plain.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.goto(`${consoleUrl}/data/knowledge/${base.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-test').waitFor({ timeout: 60_000 });
        const byAddress = await sheetCount();
        check(`17b as ${role}, a visit by address after the sheet was open starts with the sheet closed`, byAddress === 0, { sheet: byAddress });
        // 17c a citation followed and not returned from: the next visit by address finds it closed too.
        await openWithQuestion();
        await cite.click({ timeout: 60_000 });
        await page.waitForURL(/\/data\/knowledge\/documents\//, { timeout: 60_000 });
        await page.goto(`${consoleUrl}/data/knowledge/${base.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-test').waitFor({ timeout: 60_000 });
        const afterCitation = await sheetCount();
        check(`17c as ${role}, a visit by address after a followed citation starts with the sheet closed`, afterCitation === 0, { sheet: afterCitation });
        // 12 the document card says what it is, or why the document has none,
        await page.goto(`${consoleUrl}/data/knowledge/documents/${item.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const cardShown = await page.getByTestId('document-card').waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const none = await page.getByTestId('document-card-none').count();
        check(`12 as ${role}, the document page shows its written card and not the no-card line`, cardShown && none === 0, { cardShown, none });
        await context.close();
      }
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, kbModels: true, fakeModelRules: 'services/kb-service/tests/fixtures/picture-reading-fake-openai' },
);

finish();
