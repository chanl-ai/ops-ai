// uc-075 a department's PDFs become a cited answer, through the console on kb-service, ui layer:
// docs/usecases/console/knowledge-from-uploaded-pdfs.md. The ui harness's kb-service and the scripted model; signed in
// through platform-service as James. He creates a knowledge base, adds a Files source with the branch manual PDF in
// three steps, creates and syncs it and watches it index, finds it by search, asks an agent granted only that base and opens the
// citation's piece in the document; a second version of the PDF shows on Changes, and the old citation then opens on its page.
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, FILES_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { saveAgent } from '../../lib/agent_save.mjs';
import { syncEnded } from '../../lib/sync_runs.mjs';

// A failing check leaves a screenshot to look at.
const EVIDENCE = evidenceDir('uc-075');
mkdirSync(EVIDENCE, { recursive: true });

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const TAG = Math.random().toString(36).slice(2, 6);
const KB = `Lending policy ${TAG}`;
const PDFS = join(ROOT, 'services/kb-service/seed/pdfs');
const files = `http://127.0.0.1:${FILES_PORT}`;
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
// A PDF with lines of text on each page and no headings, written by hand so no library is needed.
function pagesPdf(pages) {
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', `<< /Type /Pages /Kids [${pages.map((_, i) => `${4 + i * 2} 0 R`).join(' ')}] /Count ${pages.length} >>`, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
  pages.forEach((lines, i) => {
    const stream = `BT /F1 10 Tf 14 TL 72 760 Td ${lines.map((l) => `(${l}) '`).join(' ')} ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${5 + i * 2} 0 R /Resources << /Font << /F1 3 0 R >> >> >>`);
    objs.push(`<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`);
  });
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
    try {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      const errors = [];
      const unserved = [];
      page.on('pageerror', (e) => errors.push(e.message));
      // Every knowledge call goes to kb-service; one it does not serve is a gap, not noise.
      page.on('response', (r) => r.url().includes('/v1/') && r.status() === 404 && unserved.push(`${r.request().method()} ${new URL(r.url()).pathname}`));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      // A knowledge base with its owner, then a file source that takes the PDF's bytes and syncs.
      await page.goto(`${consoleUrl}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: 'New knowledge base' }).first().click();
      await page.getByLabel('Name').fill(KB);
      // The dialog asks for no owner when the signed-in person is the default one; what it sends is checked.
      const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
      await page.getByTestId('kb-create').click();
      const createdRes = await made;
      const sentOwner = createdRes ? JSON.parse(createdRes.request().postData() ?? '{}').owner : undefined;
      check('a new knowledge base is created on kb-service with its owner, the signed-in person', createdRes?.status() === 201 && sentOwner === JAMES, { status: createdRes?.status(), sentOwner });
      await page.waitForURL(/\/knowledge\/[^/?]+/, { timeout: 60_000 });
      const kbId = new URL(page.url()).pathname.split('/').pop();

      // Add source: Files, the PDF uploaded to files-service, then Create and sync, which makes the source with the file
      // by id, attaches it to the base and starts its first sync.
      await page.getByTestId('kb-add-source').click();
      await page.getByTestId('kb-add-apps').click();
      const add = page.getByTestId('add-source-wizard');
      await add.getByTestId('add-source-kind-file').click({ timeout: 60_000 });
      await add.getByTestId('add-source-next').click();
      await add.getByTestId('add-source-name').fill(`Lending sheets ${TAG}`);
      const ticketed = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${files}/v1/files/uploads`, { timeout: 60_000 }));
      await add.locator('input[type="file"]').first().setInputFiles(join(PDFS, 'branch-operations-manual.pdf'));
      const ticket = await ticketed;
      await add.getByTestId('add-source-upload-items').locator('[data-phase="ready"]').first().waitFor({ timeout: 60_000 }).catch(() => undefined);
      await add.getByTestId('add-source-next').click();
      await add.getByRole('heading', { name: 'Defaults applied' }).waitFor({ timeout: 30_000 });
      const creating = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/sources'), { timeout: 60_000 }));
      await add.getByTestId('add-source-create').click();
      const created = await creating;
      const source = created ? (await created.json()).data : undefined;
      const sentFiles = created ? JSON.parse(created.request().postData() ?? '{}').fileIds : undefined;
      // The toast's View source opens the source; its Items tab shows the file as the sync reads it.
      const viewed = await page.locator('[data-sonner-toast]').getByRole('button', { name: 'View source' }).click({ timeout: 30_000 }).then(
        () => page.waitForURL(/\/data\/sources\/[^/?]+/, { timeout: 60_000 }).then(() => true, () => false),
        () => false,
      );
      const sourceUrl = `${consoleUrl}/integrations/sources/${source?.id}?tab=items`;
      await page.goto(sourceUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      let indexed = false;
      // Each check waits for the page to render (its tabs) after a reload; reading at once would only see the skeleton.
      for (let i = 0; i < 20 && !indexed; i++) {
        await page.getByRole('tab', { name: /^Items/ }).waitFor({ timeout: 30_000 }).catch(() => undefined);
        indexed = await page.getByText('Indexed').first().waitFor({ timeout: 2_000 }).then(() => true, () => false);
        if (!indexed) {
          await page.waitForTimeout(3_000);
          await page.reload({ waitUntil: 'domcontentloaded' });
        }
      }
      if (!indexed) await page.screenshot({ path: join(EVIDENCE, 'uc-075-source.png'), fullPage: true });
      check('the PDF uploads to files-service, the source is created with it by id, and it indexes after the first sync', ticket?.status() === 201 && created?.status() === 201 && sentFiles?.length === 1 && viewed && indexed, { upload: ticket?.status(), created: created?.status(), sentFiles, viewed, indexed, sourceUrl, items: indexed ? undefined : (await page.locator('main').innerText().catch(() => '')).slice(-400) });

      // The list finds it by search.
      await page.goto(`${consoleUrl}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByPlaceholder('Search knowledge bases…').fill(TAG);
      await page.waitForTimeout(1_500);
      const rows = await page.locator('tbody tr').filter({ hasText: KB }).count();
      check('searching the knowledge bases list finds it', rows === 1, { rows });

      // An agent granted only this base; the scripted model answers a limit question from what retrieval found, and the
      // citation is kb-service's passage from the PDF.
      const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const agent = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: `Branch desk ${TAG}`, role: 'Answers from the branch manual' }) })).json()).data;
      const grantRes = await (await saveAgent(agents, J, agent.id, { collections: [kbId] })).json();
      const granted = grantRes.data;
      if (!granted) throw new Error(`setup: grant the base: ${JSON.stringify(grantRes).slice(0, 400)}`);
      await fetch(`${agents}/v1/agents/${agent.id}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify({ version: granted.version, note: 'uc-075' }) });
      const thread = (await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: agent.id, kbIds: [kbId] }) })).json()).data;
      await page.goto(`${consoleUrl}/chat/${thread.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.waitFor({ timeout: 120_000 });
      await box.fill('What is the daily ATM withdrawal limit?');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await page.getByRole('button', { name: /^Citation 1: / }).last().waitFor({ timeout: 90_000 }).catch(() => undefined);
      await page.getByRole('button', { name: /^Citation 1: / }).last().click({ timeout: 15_000 }).catch(() => undefined);
      const popover = await page.getByRole('dialog').innerText().catch(() => '');
      const citedPage = popover.match(/p\.\s?(\d+)/)?.[1];
      const citedPiece = popover.match(/passage (\d+)/)?.[1];
      await page.getByRole('button', { name: /^Open (document|at p\.\d+|at passage \d+)$/ }).click().catch(() => undefined);
      // A PDF citation opens the original at its page; the Passages tab holds the cited piece, numbered as the citation
      // names it, marked and scrolled into view.
      await page.getByRole('tab', { name: /^Passages/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const landed = page.getByTestId('cited-piece').first();
      const shown = await landed.waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const where = shown ? await landed.innerText() : '';
      const inView = shown && (await landed.evaluate((el) => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight; }));
      const panel = await page.getByRole('dialog').last().innerText().catch(() => '');
      check(
        'the citation shows the PDF passage with page, piece, section and version and opens the document on that piece',
        /Branch Operations Manual/.test(popover) && !!citedPage && !!citedPiece && /·\s*v\d+/.test(popover) && /branch-operations-manual\.pdf/.test(panel) && where.startsWith(`#${citedPiece}\n`) && /Cited passage/.test(where) && inView,
        { popover: popover.slice(0, 240), citedPage, citedPiece, where: where.slice(0, 160), inView },
      );

      // A second version under the same file name, put in Files and added to the source by id, as the demo seed does.
      // Different bytes in James's team, so Files stores a new file under this name. Changes shows it.
      const sid = new URL(sourceUrl).pathname.split('/').pop();
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
      const v2bytes = readFileSync(join(PDFS, 'fee-schedule-v2.pdf'));
      const v2ticket = (await (await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'branch-operations-manual.pdf', size: v2bytes.length, mime: 'application/pdf', purpose: 'knowledge_source', digest: createHash('sha256').update(v2bytes).digest('hex') }) })).json()).data;
      await fetch(new URL(v2ticket.uploadUrl, files), { method: 'PUT', headers: { ...H, ...v2ticket.headers }, body: v2bytes });
      const v2file = (await (await fetch(`${files}/v1/files/uploads/${v2ticket.fileId}/complete`, { method: 'POST', headers: H })).json()).data.file;
      const v2 = await fetch(`${kb}/v1/sources/${sid}/files`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ fileIds: [v2file.id] }) });
      const synced = await fetch(`${kb}/v1/sources/${sid}/sync`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: '{}' });
      if (synced.status === 202) await syncEnded(kb, synced.clone(), H);
      // A sync's replacement is recorded as already decided (origin source_sync), so it lists under Decided.
      await page.goto(`${consoleUrl}/knowledge/changes`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      let listed = false;
      for (let i = 0; i < 10 && !listed; i++) {
        await page.getByRole('tab', { name: /^Decided/ }).click({ timeout: 30_000 }).catch(() => undefined);
        // The change takes the new file's title (the second version is a different PDF under the same name).
        listed = await page.getByRole('row', { name: /changed from v1 to v2/ }).first().waitFor({ timeout: 5_000 }).then(() => true, () => false);
        if (!listed) {
          await page.waitForTimeout(3_000);
          await page.reload({ waitUntil: 'domcontentloaded' });
        }
      }
      if (!listed) await page.screenshot({ path: join(EVIDENCE, 'uc-075-changes.png'), fullPage: true });
      check('a second version of the file shows on the Changes page', v2.status === 200 && synced.ok && listed, { upload: v2.status, sync: synced.status, listed });

      // The answer cited v1; its piece number may name other text in v2, so the citation now opens on the cited page.
      await page.goto(`${consoleUrl}/chat/${thread.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: /^Citation 1: / }).last().click({ timeout: 60_000 }).catch(() => undefined);
      await page.getByRole('button', { name: /^Open at passage \d+$/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const sheet = page.getByRole('dialog').filter({ has: page.getByRole('tab', { name: /^Content/ }) });
      // The sheet opens on the original at the cited page, with its first drawn page in view; the cited piece, if any, is marked in the Passages list.
      const onContent = await sheet.getByRole('tab', { name: /^Content/ }).getAttribute('aria-selected', { timeout: 30_000 }).then((v) => v === 'true', () => false);
      const pageDrawn = await sheet.locator('[data-page]').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('a PDF citation opens the sheet on the original with its pages drawn', onContent && pageDrawn, { onContent, pageDrawn });
      await sheet.getByRole('tab', { name: /^Passages/ }).click({ timeout: 30_000 });
      const pieces = await sheet.getByTestId('item-pieces').waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await page.waitForTimeout(1_000);
      const oldPiece = await sheet.getByTestId('cited-piece').count();
      const version = await sheet.innerText().then((t) => t.match(/\bv\d+\b/)?.[0]).catch(() => undefined);
      check('after v2 replaces it, the v1 citation opens the document without marking a piece', pieces && oldPiece === 0 && version === 'v2', { pieces, oldPiece, version });

      // A markdown document is not drawn as pages, so its citation opens the sheet on Passages. The sheet asks for the file's
      // link only once its Content tab is shown: each link is logged, and opening a sheet to read passages must not mint one.
      const linkAsked = [];
      page.on('request', (r) => /\/files\/[^/?]+\/download/.test(r.url()) && linkAsked.push(r.url()));
      const mdSource = (await (await fetch(`${kb}/v1/sources`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ type: 'push', name: `Courier notes ${TAG}`, kbIds: [kbId] }) })).json()).data;
      await fetch(`${kb}/v1/sources/${mdSource.id}/items`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'courier-cutoffs.md', content: Buffer.from('# Courier cut-offs\n\nThe daily wire transfer limit is 25,000 dollars.\n').toString('base64'), mime: 'text/markdown' }) });
      await page.waitForTimeout(5_000);
      const thread2 = (await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: agent.id, kbIds: [kbId] }) })).json()).data;
      await page.goto(`${consoleUrl}/chat/${thread2.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box2 = page.getByRole('textbox', { name: 'Message' });
      await box2.waitFor({ timeout: 120_000 });
      await box2.fill('What is the daily wire transfer limit?');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await page.getByRole('button', { name: /^Citation 1: / }).last().click({ timeout: 90_000 }).catch(() => undefined);
      const asked0 = linkAsked.length;
      await page.getByRole('button', { name: /^Open (document|at passage \d+)$/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const mdSheet = page.getByRole('dialog').filter({ has: page.getByRole('tab', { name: /^Content/ }) });
      const onPassages = await mdSheet.getByRole('tab', { name: /^Passages/ }).getAttribute('aria-selected', { timeout: 30_000 }).then((v) => v === 'true', () => false);
      await page.waitForTimeout(1_500);
      const askedOnPassages = linkAsked.length - asked0;
      await mdSheet.getByRole('tab', { name: /^Content/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const textShown = await mdSheet.getByTestId('document-text-view').getByText('Courier cut-offs').waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('a markdown citation opens the sheet on Passages with no file link asked for, and Content then asks for exactly one', onPassages && askedOnPassages === 0 && textShown && linkAsked.length - asked0 === 1, { onPassages, askedOnPassages, textShown, total: linkAsked.length - asked0 });
      await page.keyboard.press('Escape');

      // Opened again, the file's details are cached. The sheet must still start on Passages in its first render: a Content tab
      // that mounts for one render with cached details asks for the link of a file the citation never shows.
      const askedBeforeReopen = linkAsked.length;
      await mdSheet.waitFor({ state: 'hidden', timeout: 15_000 }).catch(() => undefined);
      await page.getByRole('button', { name: /^Citation 1: / }).last().click({ timeout: 30_000 }).catch(() => undefined);
      await page.getByRole('button', { name: /^Open (document|at passage \d+)$/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const reopenedOnPassages = await mdSheet.getByRole('tab', { name: /^Passages/ }).getAttribute('aria-selected', { timeout: 30_000 }).then((v) => v === 'true', () => false);
      await page.waitForTimeout(1_500);
      const askedOnReopen = linkAsked.length - askedBeforeReopen;
      check('a markdown citation opened again with the file already cached opens on Passages and asks for no file link', reopenedOnPassages && askedOnReopen === 0, { reopenedOnPassages, askedOnReopen });
      await page.keyboard.press('Escape');

      // A four-page PDF with no heading after page 1, its fact on page 3 below more than one passage of text: the citation
      // names page 3, the page its passage starts on, and opens the sheet on Content with page 3 in the viewer's frame.
      const filler = (n) => Array.from({ length: 40 }, (_, i) => `Clause ${n}.${i} covers routine branch filing rule ${n * 100 + i}.`);
      const longPdf = pagesPdf([filler(1), filler(2), [...filler(3), 'The overnight vault courier limit is forty thousand dollars per branch.'], filler(4)]);
      await fetch(`${kb}/v1/sources/${mdSource.id}/items`, { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'vault-procedures.pdf', content: longPdf.toString('base64'), mime: 'application/pdf' }) });
      // Asking before the PDF is indexed would cite an older passage, so wait for its item to settle.
      let longStatus = '';
      for (let i = 0; i < 60 && longStatus !== 'indexed' && longStatus !== 'failed'; i++) {
        const listed = await (await fetch(`${kb}/v1/sources/${mdSource.id}/items?search=vault-procedures`, { headers: H })).json().catch(() => ({}));
        const rows = Array.isArray(listed.data) ? listed.data : (listed.data?.items ?? listed.items ?? []);
        longStatus = rows.find((r) => /vault-procedures/.test(r.title ?? r.name ?? r.path ?? ''))?.status ?? '';
        if (longStatus !== 'indexed') await page.waitForTimeout(2_000);
      }
      const thread3 = (await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: agent.id, kbIds: [kbId] }) })).json()).data;
      await page.goto(`${consoleUrl}/chat/${thread3.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box3 = page.getByRole('textbox', { name: 'Message' });
      await box3.waitFor({ timeout: 120_000 });
      await box3.fill('What is the overnight vault courier limit?');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await page.getByRole('button', { name: /^Citation 1: / }).last().click({ timeout: 90_000 }).catch(() => undefined);
      const popover3 = await page.getByRole('dialog').innerText().catch(() => '');
      const cited3 = Number(popover3.match(/p\.\s?(\d+)/)?.[1]);
      await page.getByRole('button', { name: /^Open (document|at p\.\d+|at passage \d+)$/ }).click({ timeout: 15_000 }).catch(() => undefined);
      const sheet3 = page.getByRole('dialog').filter({ has: page.getByRole('tab', { name: /^Content/ }) });
      const onContent3 = await sheet3.getByRole('tab', { name: /^Content/ }).getAttribute('aria-selected', { timeout: 30_000 }).then((v) => v === 'true', () => false);
      const placed = sheet3.locator(`[data-page="${cited3}"]`);
      const placedDrawn = await placed.waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await page.waitForTimeout(1_500);
      const inFrame = placedDrawn && (await placed.evaluate((el) => { const frame = el.closest('[data-testid="document-viewer"]'); if (!frame) return false; const a = el.getBoundingClientRect(); const f = frame.getBoundingClientRect(); return a.top >= f.top - 2 && a.top < f.bottom - 40; }));
      check('a citation of page 3 text of a PDF headed only on page 1 names page 3 and opens the sheet on Content with page 3 in the viewer frame', cited3 === 3 && onContent3 && inFrame, { longStatus, cited3, popover: popover3.slice(0, 200), onContent3, placedDrawn, inFrame });
      await page.keyboard.press('Escape');

      // The composer's chip for a file not yet sent opens it in a side sheet, and the typed draft is still there after.
      await box2.fill('keep this draft');
      // Attach files opens a dialog that uploads the file; its submit puts the chip in the composer.
      await page.getByTestId('chat-attach').click({ timeout: 30_000 });
      await page.getByRole('dialog').locator('input[type="file"]').first().setInputFiles({ name: 'branch-handover.txt', mimeType: 'text/plain', buffer: Buffer.from('Handover: the safe code changes on Friday.\n') });
      await page.getByTestId('add-documents-submit').click({ timeout: 60_000 });
      await page.getByTestId('chat-attached-file-open').click({ timeout: 60_000 }).catch(() => undefined);
      const chipShown = await page.getByRole('dialog').last().getByTestId('document-text-view').getByText('the safe code changes on Friday').waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await page.keyboard.press('Escape');
      const draft = await box2.inputValue().catch(() => '');
      check('the composer chip opens the unsent file in the viewer and the typed draft is kept', chipShown && draft === 'keep this draft', { chipShown, draft });

      check('no knowledge call answered 404', unserved.length === 0, unserved);
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
