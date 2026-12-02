// uc-096 knowledge bases work end to end from the console, ui layer: docs/usecases/knowledge/make-fill-ask-and-retire-a-knowledge-base/page.md.
// Signed in through platform-service as James, every step clicked as a person would: create a base, add files and a
// page, watch them index (one fails with its reason), ask the playground a question and see the passage by page and
// section, retire the base. Each step is checked on its own, so one failing step still lets the later ones report.
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { AGENTS_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, finish, shootBothWidths, videoToGif, withUiStack } from '@ops-ai/usecase-runner/harness';
import { saveAgent } from '../../lib/agent_save.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const NAME = `Teller procedures ${TAG}`;
const PDFS = join(ROOT, 'services/kb-service/seed/pdfs');
// A one-page PDF with no text layer and nothing for OCR to read: it must fail with its reason, never index empty.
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

      // 2. Add files from the base's Sources tab: Add data source, Add source's Files kind, two PDFs, then Create and sync on the review step.
      await step('2 James adds two PDFs from the Sources tab and syncs them', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=sources`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        // Add data source → From your apps opens Add source at its first step, where Files is one kind.
        await page.getByTestId('kb-add-source').click({ timeout: 120_000 });
        await page.getByTestId('kb-add-apps').click();
        const add = page.getByTestId('add-source-wizard');
        await add.getByTestId('add-source-kind-file').click({ timeout: 60_000 });
        await add.getByTestId('add-source-next').click();
        await add.getByTestId('add-source-name').fill(`Teller PDFs ${TAG}`);
        await add.locator('input[type="file"]').first().setInputFiles([
          { name: 'branch-operations-manual.pdf', mimeType: 'application/pdf', buffer: readFileSync(join(PDFS, 'branch-operations-manual.pdf')) },
          { name: 'scanned-notice.pdf', mimeType: 'application/pdf', buffer: SCAN },
        ]);
        // Next refuses while a file is still uploading or being scanned, as a person would see; wait until both are stored.
        const ready = add.getByTestId('add-source-upload-items').locator('[data-phase="ready"]');
        for (let i = 0; i < 120 && (await ready.count()) < 2; i++) await page.waitForTimeout(500);
        await add.getByTestId('add-source-next').click();
        await add.getByRole('heading', { name: 'Defaults applied' }).waitFor({ timeout: 30_000 });
        const created = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/sources'), { timeout: 120_000 }));
        await add.getByTestId('add-source-create').click();
        const res = await created;
        const sent = res ? JSON.parse(res.request().postData() ?? '{}') : {};
        // Create and sync attaches the source to this base and starts its first sync in the background; step 3 checks
        // what that sync made of each file.
        const closed = await add.waitFor({ state: 'detached', timeout: 30_000 }).then(() => true, () => false);
        check('2 James adds two PDFs from the Sources tab and syncs them', res?.status() === 201 && sent.type === 'file' && sent.fileIds?.length === 2 && sent.sync === true && sent.kbIds?.[0] === kbId && closed, { status: res?.status(), fileIds: sent.fileIds?.length, sync: sent.sync, kbIds: sent.kbIds, closed });
      });

      // 3. Watch ingestion on the base: the manual indexed, the scan failed with its reason; the list counts one document and
      // shows the base degraded by the failure.
      await step('3 the base shows each document indexed or failed with its reason, and the list counts them', async () => {
        // The scan's reading ends in the background (no text, even by OCR); the page shows it failed once it has.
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
        check('3 the base shows each document indexed or failed with its reason, and the list counts them', indexed === 1 && reason && documents === '1' && health === 'Degraded', { indexed, reason, heads, cells });
      });

      // 4. Add a page: a titled text written in the console, indexed like a file.
      clipStart = Date.now();
      await step('4 James writes a page in the console and it indexes', async () => {
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('kb-add-source').click({ timeout: 60_000 });
        await page.getByTestId('kb-add-text').click();
        const dialog = page.getByRole('dialog', { name: 'Add a page' });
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
        const passages = page.getByTestId('search-trace').getByRole('row').filter({ hasText: /Branch Operations Manual · v\d+ · page \d+/ });
        const cited = await passages.first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const passage = cited ? (await passages.first().innerText()).replace(/\s+/g, ' ') : '';
        // The first cell is the passage's section, then the document, its version and page.
        const section = passage.split('Branch Operations Manual')[0].trim();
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
        await page.locator('#set-size').fill('500');
        await page.locator('#set-limit').fill('3');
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
          JSON.stringify(preset) === JSON.stringify(['5', '0.65']) && res?.status() === 200 && JSON.stringify(kept) === JSON.stringify(['500', '3', 'Ask a teller lead about that.']) && unread === 0 && answer === 'Ask a teller lead about that.',
          { preset, status: res?.status(), kept, unread, answer },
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

      // 7. The agent page's knowledge picker searches on the server, so the 118th of 120 bases is found by its name, picked,
      // stored by id and shown by name after a reload. (The tools picker beside it is uc-agents-1.)
      await step('7 James picks the 118th base on an agent page through a server search', async () => {
        const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
        const pick = (i) => `Picker ${TAG} ${String(i).padStart(3, '0')}`;
        const bases = [];
        for (let i = 0; i < 120; i++) bases.push((await (await fetch(`${kb}/v1/knowledge-bases`, { method: 'POST', headers: J, body: JSON.stringify({ name: pick(i), owner: 'Operations' }) })).json()).data);
        const agent = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: `Picker desk ${TAG}`, role: 'Answers from many bases' }) })).json()).data;
        const asked = [];
        page.on('request', (r) => /\/options\?/.test(r.url()) && asked.push(r.url()));
        // Knowledge is a tab of its own, at its own address.
        await page.goto(`${consoleUrl}/build/agents/${agent.id}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('agent-knowledge-picker').getByRole('button', { name: 'Add', exact: true }).click({ timeout: 120_000 });
        await page.getByPlaceholder('Search knowledge bases…').fill(pick(117));
        const offered = page.getByRole('option', { name: new RegExp(pick(117)) });
        await offered.waitFor({ timeout: 30_000 }).catch(() => undefined);
        const searched = (await offered.count()) === 1 && asked.some((u) => u.startsWith(kb) && u.includes('knowledge-bases/options') && new URL(u).searchParams.get('search') === pick(117));
        const saved = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes(`/v1/agents/${agent.id}/spec`), { timeout: 60_000 }));
        await offered.click();
        await page.keyboard.press('Escape');
        await saved;
        await page.getByTestId('agent-knowledge-rows').getByText(pick(117)).waitFor({ timeout: 15_000 }).catch(() => undefined);
        await page.locator('[data-testid="save-state"][data-state="saved"]').first().waitFor({ timeout: 30_000 }).catch(() => undefined);
        const stored = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.getByTestId('agent-knowledge-rows').getByText(pick(117)).waitFor({ timeout: 60_000 }).catch(() => undefined);
        check(
          '7 James picks the 118th base on an agent page through a server search',
          searched && stored.collections?.includes(bases[117].id) && (await page.getByTestId('agent-knowledge-rows').getByText(pick(117)).count()) === 1,
          { searched, collections: stored.collections, asked: asked.slice(-3) },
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
