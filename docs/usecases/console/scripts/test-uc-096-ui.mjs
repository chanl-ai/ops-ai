// uc-096 knowledge bases work end to end from the console, ui layer: docs/usecases/knowledge/knowledge-base-end-to-end.md.
// Signed in through platform-service as James, every step clicked as a person would: create a base, add files and a
// page, watch them index (one fails with its reason), ask the playground a question and see the passage by page and
// section, retire the base. Each step is checked on its own, so one failing step still lets the later ones report.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { AGENTS_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, shootBothWidths, videoToGif, withUiStack } from '@ops-ai/usecase-runner/harness';
import { saveAgent } from '../../lib/agent_save.mjs';
import { openResult } from '../../lib/test_panel.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const NAME = `Teller procedures ${TAG}`;
const PDFS = join(ROOT, 'services/kb-service/seed/pdfs');
// Whether this machine reads scans, as documents-service does: with OCR the blank page below was looked at and holds no
// words, so it is indexed with a warning and the base stays healthy; without OCR nobody looked, so it fails with its
// reason and the base is degraded.
const OCR = (() => {
  try {
    execFileSync('which', ['tesseract'], { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
})();
const BASE_HEALTH = OCR ? 'Healthy' : 'Degraded';
// A one-page PDF with no text layer and nothing for OCR to read: never indexed as if it held text.
const SCAN = Buffer.from(
  '%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n' +
    '3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n' +
    'xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n0000000052 00000 n \n0000000101 00000 n \n' +
    'trailer<</Size 4/Root 1 0 R>>\nstartxref\n164\n%%EOF\n',
);
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 300));
    return undefined;
  }
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    let kbId;
    try {
      const videos = mkdtempSync(join(tmpdir(), 'uc-096-video-'));
      const recording = Date.now();
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, recordVideo: { dir: videos, size: { width: 1440, height: 900 } } });
      const page = await context.newPage();
      let clipStart = 0;
      let clipMs = 0;
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      // 1. Create a base from the list; the person lands on it.
      await step('1 James creates a knowledge base and lands on it', async () => {
        await page.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('button', { name: 'New knowledge base' }).click({ timeout: 120_000 });
        const dialog = page.getByRole('dialog', { name: 'New knowledge base' });
        await dialog.locator('#kb-name').fill(NAME);
        await dialog.locator('#kb-desc').fill('Teller procedures and limits.');
        await dialog.getByTestId('kb-preset-precise').click();
        const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
        await dialog.getByTestId('kb-create').click();
        const res = await made;
        kbId = res ? (await res.json()).data?.id : undefined;
        const landed = await page.waitForURL(`**/knowledge/${kbId}**`, { timeout: 60_000 }).then(() => true, () => false);
        const title = await page.getByRole('heading', { name: NAME }).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        check('1 James creates a knowledge base and lands on it', res?.status() === 201 && landed && title, { status: res?.status(), url: page.url(), title });
      });

      // 1b. A picker keeps its choices for half a minute, and a page load empties them. So the picker is opened before
      // the base is made, every move after that stays inside the app, and the second look comes within the half minute;
      // in another order, or later, this step cannot fail.
      await step('1b a base made a moment ago is offered to an agent without a reload', async () => {
        const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
        const agent = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: `Branch desk ${TAG}`, role: 'Answers questions about branch hours' }) })).json()).data;
        const hours = `Branch hours ${TAG}`;
        // Moves as a click on a link does, so the lists already read stay in memory.
        const move = async (path) => {
          await page.evaluate((p) => window.next.router.push(p), path);
          await page.waitForURL((u) => u.pathname === path, { timeout: 60_000 });
        };
        const offered = async (wait) => {
          await page.getByTestId('agent-knowledge-picker').first().click({ timeout: 120_000 });
          const picker = page.getByRole('dialog').last();
          await picker.getByText(NAME).first().waitFor({ timeout: 30_000 });
          const found = await picker.getByText(hours).first().waitFor({ timeout: wait }).then(() => true, () => false);
          await page.keyboard.press('Escape');
          await picker.waitFor({ state: 'detached', timeout: 30_000 });
          return found;
        };
        await page.goto(`${consoleUrl}/build/agents/${agent.id}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('agent-knowledge-picker').first().waitFor({ timeout: 120_000 });
        const looked = Date.now();
        const before = await offered(1_000);
        await move('/data/knowledge');
        await page.getByRole('button', { name: 'New knowledge base' }).click({ timeout: 60_000 });
        const dialog = page.getByRole('dialog', { name: 'New knowledge base' });
        await dialog.locator('#kb-name').fill(hours);
        const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
        await dialog.getByTestId('kb-create').click();
        const id = (await (await made).json()).data?.id;
        await page.waitForURL(`**/knowledge/${id}**`, { timeout: 60_000 });
        await move(`/build/agents/${agent.id}/knowledge`);
        const seconds = Math.round((Date.now() - looked) / 1000);
        const after = await offered(5_000);
        check('1b a base made a moment ago is offered to an agent without a reload', !before && after && seconds < 30, { before, after, seconds });
        await fetch(`${kb}/v1/knowledge-bases/${id}`, { method: 'DELETE', headers: J });
      });

      // 2. Add files from the base's Sources tab: Add data source, Upload files, two PDFs, then Add, which reads them at once.
      await step('2 James adds two PDFs from the Sources tab and they are read', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=sources`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-add-source').click({ timeout: 120_000 });
        await page.getByTestId('kb-add-files').click();
        const add = page.getByRole('dialog', { name: 'Upload files' });
        await add.getByTestId('add-documents-upload').locator('input[type="file"]').first().setInputFiles([
          { name: 'branch-operations-manual.pdf', mimeType: 'application/pdf', buffer: readFileSync(join(PDFS, 'branch-operations-manual.pdf')) },
          { name: 'scanned-notice.pdf', mimeType: 'application/pdf', buffer: SCAN },
        ]);
        // Add stays off while a file is still uploading or being scanned, as a person would see; the click waits for it.
        const created = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/knowledge-bases/${kbId}/documents`), { timeout: 120_000 }));
        await add.getByTestId('add-documents-submit').click({ timeout: 120_000 });
        const res = await created;
        const sent = res ? JSON.parse(res.request().postData() ?? '{}') : {};
        // Adding puts the files in the base's own documents source and reads them; step 3 checks what became of each.
        const closed = await add.waitFor({ state: 'hidden', timeout: 30_000 }).then(() => true, () => false);
        check('2 James adds two PDFs from the Sources tab and they are read', [200, 202].includes(res?.status()) && sent.fileIds?.length === 2 && closed, { status: res?.status(), fileIds: sent.fileIds?.length, closed });
      });

      // 3. Watch ingestion on the base: the manual indexed, the scan with its reason (a warning where OCR looked at it, a
      // failure where nobody could); the list counts both documents and shows the base degraded only by a failure.
      await step('3 the base shows each document indexed or failed with its reason, and the list counts them', async () => {
        // The scan's reading ends in the background; the page shows its reason once it has ("No text was found" or "no
        // text that could be read").
        let reason = false;
        for (let tries = 0; tries < 6 && !reason; tries++) {
          await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          reason = await page.getByRole('row', { name: /scanned-notice/ }).getByText(/no text/i).filter({ visible: true }).first().waitFor({ timeout: 10_000 }).then(() => true, () => false);
        }
        await shootBothWidths(page, 'knowledge', 'uc-096-documents', async () => page.waitForTimeout(600));
        await page.setViewportSize({ width: 1440, height: 900 });
        const manual = page.getByRole('row', { name: /Branch Operations Manual/ });
        if (!(await manual.waitFor({ timeout: 60_000 }).then(() => true, () => false))) {
          throw new Error(`no manual row; rows: ${JSON.stringify(await page.getByRole('row').allInnerTexts())}`);
        }
        const indexed = await manual.getByText('Indexed').count();
        await page.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const row = page.getByRole('row', { name: new RegExp(NAME) });
        if (!(await row.waitFor({ timeout: 60_000 }).then(() => true, () => false))) {
          throw new Error(`no base row; rows: ${JSON.stringify(await page.getByRole('row').allInnerTexts())}`);
        }
        // Read the cells by column header, so the count checked is the Documents column, not another that holds 1.
        const heads = (await page.getByRole('columnheader').allInnerTexts()).map((h) => h.trim());
        const cells = (await row.getByRole('cell').allInnerTexts()).map((c) => c.trim());
        const documents = cells[heads.indexOf('Documents')];
        const health = cells[heads.indexOf('Health')];
        check('3 the base shows each document indexed or failed with its reason, and the list counts them', indexed === 1 && reason && documents === '2' && health === BASE_HEALTH, { indexed, reason, heads, cells, expected: BASE_HEALTH });
      });

      // 3b. The same base tells the same story where it is read from: the Overview's Passages tile gives the count with
      // no per-document figure (documents include the failed one), and the source page's Used by row says Degraded.
      await step('3b the Overview and the source page tell the same story about the failed document', async () => {
        // A base opens on its Documents tab, so the person clicks Overview, as the tab strip offers it.
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('tab', { name: 'Overview' }).click({ timeout: 60_000 });
        await page.waitForURL('**tab=overview**', { timeout: 30_000 });
        const label = page.getByText('Chunks', { exact: true }).first();
        await label.waitFor({ timeout: 60_000 });
        const tile = (await label.locator('xpath=..').innerText()).replace(/\s+/g, ' ').trim();
        const passages = /^Chunks [1-9][\d,]*$/.test(tile);
        // The Overview lists only sources that sync, so the source of uploaded files is reached from a document's row menu.
        await page.getByRole('tab', { name: 'Documents' }).click({ timeout: 30_000 });
        const uploaded = page.getByRole('row', { name: /Branch Operations Manual/ });
        await uploaded.getByRole('button', { name: 'Open menu' }).click({ timeout: 60_000 });
        await page.getByRole('menuitem', { name: 'Settings' }).click({ timeout: 30_000 });
        await page.waitForURL('**/data/sources/**', { timeout: 60_000 });
        await page.getByRole('tab', { name: 'Overview' }).click({ timeout: 60_000 });
        const degraded = await page.getByRole('link', { name: new RegExp(`${NAME}.*${BASE_HEALTH}`) }).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        check('3b the Overview and the source page tell the same story about the scan', passages && degraded, { tile, degraded, expected: BASE_HEALTH, url: page.url() });
      });

      // 3c. The source's Settings tab is one form: Enter saves a changed, valid page once and does nothing when it is
      // unchanged or invalid, and the add buttons inside it never save it. The name is put back at the end.
      await step('3c the source Settings save on Enter, once, and only a changed valid page', async () => {
        await page.goto(`${page.url().split('?')[0]}?tab=settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const name = page.locator('#set-name');
        await name.waitFor({ timeout: 60_000 });
        const before = await name.inputValue();
        const patches = [];
        const onRequest = (r) => r.method() === 'PATCH' && /\/v1\/sources\//.test(r.url()) && patches.push(r.postData() ?? '');
        page.on('request', onRequest);
        try {
          const settle = () => page.waitForTimeout(1000);
          await name.press('Enter');
          await settle();
          const unchanged = patches.length;
          await name.fill(`${before} renamed`);
          await page.getByRole('button', { name: 'Add rule', exact: true }).click();
          await page.getByRole('button', { name: 'Add mapping', exact: true }).click();
          await settle();
          const adds = patches.length;
          await page.getByRole('button', { name: 'Discard' }).click();
          await name.fill('a');
          await name.press('Enter');
          await settle();
          const invalid = patches.length;
          await name.fill(`${before} renamed`);
          const saved = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && /\/v1\/sources\//.test(r.url()), { timeout: 60_000 }));
          await name.press('Enter');
          const res = await saved;
          await settle();
          const sent = patches.length;
          const body = patches[0] ?? '';
          check('3c the source Settings save on Enter, once, and only a changed valid page', unchanged === 0 && adds === 0 && invalid === 0 && res?.status() === 200 && sent === 1 && body.includes(`${before} renamed`), { unchanged, adds, invalid, status: res?.status(), sent });
          // Put the name back for the steps after this, by the same route.
          await name.fill(before);
          const restored = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && /\/v1\/sources\//.test(r.url()), { timeout: 60_000 }));
          await name.press('Enter');
          await restored;
        } finally {
          page.off('request', onRequest);
        }
      });

      // 4. Write a page: a titled text written in the console, indexed like a file.
      clipStart = Date.now();
      await step('4 James writes a page in the console and it indexes', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-add-source').click({ timeout: 60_000 });
        await page.getByTestId('kb-add-text').click();
        const dialog = page.getByRole('dialog', { name: 'Write a page' });
        await dialog.getByLabel('Title').fill('Cash drawer limits');
        await dialog.getByLabel('Text').fill('## Drawer limit\n\nA teller drawer holds at most 5,000 dollars in cash at any time.');
        const saved = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/knowledge-bases\/[^/]+\/pages$/.test(r.url()), { timeout: 60_000 }));
        await dialog.getByRole('button', { name: 'Add page' }).click();
        const res = await saved;
        const row = await page.getByRole('row', { name: /Cash drawer limits/ }).getByText('Indexed').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        check('4 James writes a page in the console and it indexes', res?.status() === 201 && row, { status: res?.status(), row });
      });

      // 5. Test a question in the playground: the search's passages name the manual by page and section, and no control
      // that is not built is offered. An agent's answer needs an agent citing the base, which this base has none of yet.
      await step('5 the playground finds the cited passage by page and section', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=playground`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const unbuilt = await page.getByText(/^(Rerank|Rewritten|Compare two configurations)$/).count();
        await page.getByLabel('Question').fill('What is the daily ATM withdrawal limit?');
        const asked = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/query$/.test(r.url()), { timeout: 60_000 }));
        await page.keyboard.press('Enter');
        const res = await asked;
        await openResult(page).catch(() => undefined);
        const passages = page.getByTestId('pg-piece-link').filter({ hasText: /Branch Operations Manual\s*· pp?\. [\d-]+, \S/ });
        const cited = await passages.first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const passage = cited ? (await passages.first().innerText()).replace(/\s+/g, ' ') : '';
        // A result names the document, its page, then the section.
        const section = passage.split(/pp?\. [\d-]+, /)[1]?.trim();
        check('5 the playground finds the cited passage by page and section', res?.status() === 200 && cited && !!section && unbuilt === 0, { status: res?.status(), passage: passage.slice(0, 200), unbuilt });
        await page.waitForTimeout(800);
        clipMs = Date.now() - clipStart;
        await shootBothWidths(page, 'knowledge', 'uc-096-playground', async () => page.waitForTimeout(600));
        await page.setViewportSize({ width: 1440, height: 900 });
      });

      // 6a. Settings: the Precise preset's values are filled; one change in each section is saved and kept after a
      // reload, and the Playground says the base's own no-answer message when nothing passes the floors.
      await step('6a Settings keep a change in each section and the search uses them', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-settings').waitFor({ timeout: 60_000 });
        const preset = [await page.locator('#set-limit').inputValue(), await page.locator('#set-keyword-floor').inputValue()];
        // The group list, beside the settings and as a row under 1024px: the last group chosen is in view and marked.
        const groups = page.getByTestId('settings-groups');
        const chosen = [];
        for (const width of [1440, 390]) {
          await page.setViewportSize({ width, height: 900 });
          await groups.getByRole('link', { name: 'Access' }).click();
          await page.waitForTimeout(900);
          chosen.push((await groups.locator('[aria-current=true]').innerText()) === 'Access' && (await page.locator('#settings-access').evaluate((el) => el.getBoundingClientRect().top >= 0 && el.getBoundingClientRect().top < innerHeight)) && (await groups.isVisible()));
        }
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.locator('#set-size').fill('500');
        await page.locator('#set-limit').fill('3');
        const marked = await groups.getByRole('link', { name: /Chunks.*unsaved/ }).count();
        await page.locator('#set-no-answer').fill('Ask a teller lead about that.');
        // Stale after and Offer as an MCP tool are not shown until freshness and an MCP search tool read them.
        const unread = await page.locator('#set-stale, #set-tool-name, [data-testid="kb-settings-mcp"]').count();
        const saved = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().endsWith(`/v1/knowledge-bases/${kbId}`), { timeout: 60_000 }));
        await page.getByTestId('kb-settings-save').click();
        const res = await saved;
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.getByTestId('kb-settings').waitFor({ timeout: 60_000 });
        const kept = [await page.locator('#set-size').inputValue(), await page.locator('#set-limit').inputValue(), await page.locator('#set-no-answer').inputValue()];
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=playground`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByLabel('Question').fill('What colour is the vault door?');
        const asked = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/query$/.test(r.url()), { timeout: 60_000 }));
        await page.keyboard.press('Enter');
        const answer = (await (await asked)?.json())?.data?.answer;
        check(
          '6a Settings keep a change in each section and the search uses them',
          JSON.stringify(preset) === JSON.stringify(['5', '0.65']) && res?.status() === 200 && JSON.stringify(kept) === JSON.stringify(['500', '3', 'Ask a teller lead about that.']) && unread === 0 && chosen.every(Boolean) && marked === 1 && answer === 'Ask a teller lead about that.',
          { preset, status: res?.status(), kept, unread, chosen, marked, answer },
        );
      });

      // 6. Retire a base an agent cites: the name must be typed, the dialog names the agent, the base leaves the list,
      // and kb-service no longer serves it. An agent still naming it answering from its other bases is
      // services/kb-service/tests/test_retrieval.py.
      await step('6 James retires a base an agent cites by typing its name, and it leaves the list', async () => {
        const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
        const agent = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: `Teller desk ${TAG}`, role: 'Answers teller questions' }) })).json()).data;
        await saveAgent(agents, J, agent.id, { collections: [kbId] });
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('button', { name: /More|Actions/ }).first().click({ timeout: 60_000 });
        await page.getByRole('menuitem', { name: /Delete|Retire/ }).click();
        const confirm = page.getByRole('dialog').last();
        const names = await confirm.getByText(`Teller desk ${TAG}`).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const button = confirm.getByRole('button', { name: /Delete|Retire/ }).last();
        const lockedBefore = await button.isDisabled();
        await confirm.getByRole('textbox').fill(NAME);
        const removed = armed(page.waitForResponse((r) => r.request().method() === 'DELETE' && r.url().includes(`/v1/knowledge-bases/${kbId}`), { timeout: 60_000 }));
        await button.click();
        const res = await removed;
        await page.waitForURL((u) => u.pathname === '/data/knowledge', { timeout: 60_000 }).catch(() => undefined);
        const listed = await page.getByRole('row', { name: new RegExp(NAME) }).count();
        const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
        const gone = (await fetch(`${kb}/v1/knowledge-bases/${kbId}`, { headers: H })).status;
        check(
          '6 James retires a base an agent cites by typing its name, and it leaves the list',
          names && lockedBefore && (res?.status() ?? 0) === 204 && gone === 404 && listed === 0,
          { names, lockedBefore, status: res?.status(), gone, listed },
        );
      });

      check('no page errors', errors.length === 0, errors);
      await context.close();
      videoToGif(videos, 'knowledge', 'uc-096-base-end-to-end', clipStart - recording, clipMs);
      rmSync(videos, { recursive: true, force: true });
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
