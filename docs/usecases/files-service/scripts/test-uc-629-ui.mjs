// uc-629 A file's page shows its preview or says why not, ui layer: docs/usecases/files-service/file-page-preview.md.
// Priya (admin) and Ravi (viewer) open a PDF, an image, a text file, a markdown file, a CSV, a Word file and a PDF whose stored bytes are gone, none of them
// read for text yet, at 1280 and 390. Screenshots go to the evidence folder. Platform sign-in; no model call.
import { readFileSync, readdirSync, statSync, unlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { FILES_PORT, ROOT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PRIYA, as } from '../../lib/workflow_ui.mjs';

const RAVI = 'r.menon@harborpine.example';
const files = `http://127.0.0.1:${FILES_PORT}`;
const SHOTS = evidenceDir('629', 'uc');
// Bytes of this run only: the same bytes as a file the team already holds complete as that file, under its name.
const RUN = Buffer.from(`\n% uc-629 ${Date.now()}\n`);
const own = (bytes) => Buffer.concat([bytes, RUN]);
// Four pages, written by hand so no library is needed: page 4 starts well below a viewer frame that shows page 1.
function fourPagePdf() {
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [4 0 R 6 0 R 8 0 R 10 0 R] /Count 4 >>', '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
  for (let n = 1; n <= 4; n++) {
    const stream = `BT /F1 18 Tf 72 720 Td (Vault procedures, page ${n}) Tj ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${2 * n + 3} 0 R /Resources << /Font << /F1 3 0 R >> >> >>`);
    objs.push(`<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`);
  }
  let out = '%PDF-1.4\n';
  const at = [];
  objs.forEach((o, i) => { at.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, '0')} 00000 n \n`).join('')}`;
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}
const LONG = { name: 'vault-procedures.pdf', mime: 'application/pdf', purpose: 'knowledge_source', bytes: own(fourPagePdf()) };
const FILES = [
  { key: 'pdf', name: 'levy-notice.pdf', mime: 'application/pdf', purpose: 'knowledge_source', bytes: own(readFileSync(join(ROOT, 'services/documents-service/tests/fixtures/restraining/TEST012.pdf'))), shows: 'pages' },
  { key: 'image', name: 'channel-activity.png', mime: 'image/png', purpose: 'case_attachment', bytes: own(readFileSync(join(ROOT, 'docs/console/approved/channels/activity-400.png'))), shows: 'pages' },
  { key: 'text', name: 'branch-hours.txt', mime: 'text/plain', purpose: 'case_attachment', bytes: own(Buffer.from('Branches open 9 to 5 on weekdays.\n')), shows: 'text' },
  { key: 'gone', name: 'retail-product-sheet.pdf', mime: 'application/pdf', purpose: 'knowledge_source', bytes: own(Buffer.concat([readFileSync(join(ROOT, 'services/documents-service/tests/fixtures/restraining/TEST012.pdf')), Buffer.from('% gone\n')])), shows: 'missing', drop: true },
  // Markdown is untrusted: its image must not be requested and its script must not run.
  { key: 'markdown', name: 'release-notes.md', mime: 'text/markdown', purpose: 'case_attachment', bytes: own(Buffer.from("# Branch hours\n\n- Weekdays 9 to 5\n- Saturday 9 to 1\n\n| Day | Hours |\n| --- | --- |\n| Mon | 9 to 5 |\n\n![tracker](https://example.invalid/pixel.png)\n\n<script>document.title = 'pwned';</script>\n")), shows: 'markdown' },
  { key: 'csv', name: 'branch-list.csv', mime: 'text/csv', purpose: 'case_attachment', bytes: own(Buffer.from('Branch,Hours\nNorth,"9 to 5, weekdays"\nSouth,9 to 1\n')), shows: 'csv' },
  { key: 'word', name: 'lending-memo.docx', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', purpose: 'case_attachment', bytes: own(Buffer.concat([Buffer.from([0x50, 0x4b, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00]), Buffer.from('word/document.xml')])), shows: 'none' },
];

async function upload(headers, f) {
  const ticket = (await (await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers, body: JSON.stringify({ name: f.name, size: f.bytes.length, mime: f.mime, purpose: f.purpose }) })).json()).data;
  await fetch(`${files}/v1/files/uploads/${ticket.fileId}/content`, { method: 'PUT', headers: { ...headers, ...ticket.headers, 'Content-Type': f.mime }, body: f.bytes });
  return (await (await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers })).json()).data.file.id;
}

/** The stored object of a file, in the run's files directory: removed to leave a row whose bytes are gone. */
function dropBytes(fileId) {
  const walk = (dir) => readdirSync(dir).flatMap((n) => (statSync(join(dir, n)).isDirectory() ? walk(join(dir, n)) : n.startsWith(fileId) ? [join(dir, n)] : []));
  const found = readdirSync(tmpdir()).filter((d) => d.startsWith('usecase-files-')).flatMap((d) => walk(join(tmpdir(), d)));
  for (const f of found) unlinkSync(f);
  return found;
}

async function signIn(browser, consoleUrl, email, width) {
  const page = await (await browser.newContext({ viewport: { width, height: 900 } })).newPage();
  page.problems = [];
  // Every address the page asks for, so a check can say a link was not followed.
  page.outbound = [];
  page.on('request', (r) => page.outbound.push(r.url()));
  page.on('pageerror', (e) => page.problems.push(`error ${e.message}`));
  // Next cancels its tab prefetches (`_rsc`) when the page changes; those aborts are not failures of the page.
  // Static chunks and GETs are cancelled the same way when the walk navigates away.
  page.on('requestfailed', (r) => !(r.failure()?.errorText === 'net::ERR_ABORTED' && (new URL(r.url()).searchParams.has('_rsc') || /\/_next\/static\//.test(r.url()) || r.method() === 'GET')) &&page.problems.push(`failed ${r.url()} ${r.failure()?.errorText}`));
  page.on('response', (r) => r.status() === 404 && /documents\/layout/.test(r.url()) && page.problems.push(`404 ${r.url()}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Work email').fill(email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

await withUiStack(
  async (consoleUrl) => {
    const P = await as(PRIYA);
    for (const f of FILES) f.id = await upload(P, f);
    LONG.id = await upload(P, LONG);
    const dropped = dropBytes(FILES.find((f) => f.drop).id);
    check('0 one PDF is left with its record but not its bytes, as on the shared stack', dropped.length >= 1 && dropped.every((d) => d.includes(FILES.find((f) => f.drop).id)), { dropped });
    const browser = await chromium.launch();
    try {
      for (const [who, email] of [['admin', PRIYA], ['viewer', RAVI]]) {
        for (const width of [1280, 390]) {
          const page = await signIn(browser, consoleUrl, email, width);
          for (const f of FILES) {
            const tag = `${who}-${f.key}-${width}`;
            page.problems.length = 0;
            await page.goto(`${consoleUrl}/files/${f.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await page.getByText(f.name).first().waitFor({ timeout: 60_000 }).catch(async (e) => {
              await page.screenshot({ path: join(SHOTS, `failed-${tag}.png`) });
              throw new Error(`${String(e).split('\n')[0]} at ${page.url()}: ${(await page.locator('main').innerText().catch(() => '')).slice(0, 200)}`);
            });
            const settled = {
              pages: () => page.getByTestId('viewer-page-1').waitFor({ timeout: 60_000 }),
              text: () => page.getByTestId('document-text-view').getByText('Branches open 9 to 5').waitFor({ timeout: 60_000 }),
              markdown: () => page.getByTestId('document-text-view').getByRole('heading', { name: 'Branch hours' }).waitFor({ timeout: 60_000 }),
              csv: () => page.getByTestId('document-csv-view').getByText('9 to 5, weekdays').waitFor({ timeout: 60_000 }),
              none: () => page.getByText('No preview for .docx files. Download it to open it.').waitFor({ timeout: 60_000 }),
              missing: () => page.getByText('missing from storage').waitFor({ timeout: 60_000 }),
            }[f.shows];
            const shown = await settled().then(() => true, () => false);
            await page.waitForTimeout(1500);
            const banner = await page.getByTestId('services-down').count();
            // Markdown from an uploaded file: its image is not requested, its script does not run, and the page keeps its title.
            const safe = f.shows !== 'markdown' || ((await page.getByTestId('document-text-view').locator('img').count()) === 0 && !page.outbound.some((u) => u.includes('example.invalid')) && !(await page.title()).includes('pwned') && (await page.getByText('Image blocked').count()) > 0);
            // A table says how many rows it has.
            const rowsSaid = f.shows !== 'csv' || (await page.getByTestId('document-csv-view').getByText(/\b\d+ rows?\b/).count()) > 0;
            await page.screenshot({ path: join(SHOTS, `file-${tag}.png`), fullPage: true });
            const wide = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
            check(`${FILES.indexOf(f) + 1} ${tag}: ${{ pages: 'its pages show', text: 'its text shows', markdown: 'it is drawn as markdown with its image and script left out', csv: 'it is a table that says its row count', none: 'it says there is no preview and offers the download', missing: 'the preview says its content is missing' }[f.shows]}, with no outage banner, no failed request and no layout 404`, shown && safe && rowsSaid && banner === 0 && page.problems.length === 0 && !wide, { shown, safe, rowsSaid, banner, wide, problems: page.problems.slice(0, 3) });
          }
          // A citation opens a file at its page: page 4 of the four-page PDF sits inside the viewer's frame, not below it.
          page.problems.length = 0;
          await page.goto(`${consoleUrl}/files/${LONG.id}?page=4`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const placed = page.locator('[data-page="4"]');
          const placedDrawn = await placed.waitFor({ timeout: 60_000 }).then(() => true, () => false);
          await page.waitForTimeout(1500);
          const inFrame = placedDrawn && (await placed.evaluate((el) => { const frame = el.closest('[data-testid="document-viewer"]'); if (!frame) return false; const a = el.getBoundingClientRect(); const f = frame.getBoundingClientRect(); return a.top >= f.top - 2 && a.top < f.bottom - 40; }));
          check(`8 ${who}-page4-${width}: a file opened at page 4 has that page inside the viewer frame, with no failed request`, inFrame && page.problems.length === 0, { placedDrawn, inFrame, problems: page.problems.slice(0, 3) });
          await page.context().close();
        }
      }
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
