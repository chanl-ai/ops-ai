// uc-138 knowledge, source and file pages follow what the caller may do with each record, ui layer:
// docs/usecases/console/record-pages-follow-record-flags.md. Platform sign-in; Priya is Operations' admin, Ravi
// its viewer. Each page's controls must match the record's own canEdit / canDelete as its service answers them.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { FILES_PORT, KB_PORT, PLATFORM_PORT, ROOT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

import { scanMode } from '../../lib/scan_mode.mjs';

const SHOTS = evidenceDir('138', 'uc');
mkdirSync(SHOTS, { recursive: true });
const kb = `http://127.0.0.1:${KB_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const as = async (email) => ({ Authorization: `Bearer ${await tokenFor(email)}`, 'X-Team-Id': 'team_ops' });
const json = async (r) => {
  const body = await r.json();
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};
const PEOPLE = [
  ['Priya', 'p.shah@harborpine.example'],
  ['Ravi', 'r.menon@harborpine.example'],
];

// The industry's harmless test string, which files-service's test scanner calls infected.
const TEST_VIRUS = ['X5O!P%@AP[4\\PZX54(P^)7CC)7}$', 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$', 'H+H*'].join('');

async function upload(headers, name, content = '') {
  const body = Buffer.from(`${name} ${Date.now()} ${content}`);
  const ticket = await json(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify({ name, size: body.length, mime: 'text/plain', purpose: 'knowledge_source', digest: createHash('sha256').update(body).digest('hex') }) }));
  const put = await fetch(new URL(ticket.uploadUrl, files), { method: 'PUT', headers: { ...headers, ...ticket.headers }, body });
  if (!put.ok) throw new Error(`setup: upload of ${name} answered ${put.status}`);
  return (await json(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers }))).file;
}

/** Records a verdict on the file as the scanner service does, so no real scanner is needed. */
async function scanVerdict(headers, fileId, status) {
  const tenant = JSON.parse(Buffer.from(headers.Authorization.split('.')[1], 'base64url').toString()).tenant_id;
  const mint = 'import sys; from ops_identity import dev_service_signer; from ops_identity.testing import service_token; print(service_token(dev_service_signer(), service="scanner", audience="files", tenant_id=sys.argv[1], scopes=["files:decide"]))';
  const token = execFileSync('uv', ['run', 'python', '-c', mint, tenant], { cwd: join(ROOT, 'services/files-service'), encoding: 'utf8' }).trim();
  return json(await fetch(`${files}/v1/files/scan-results`, { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ fileId, status, engine: 'clamav' }) }));
}

async function openSheet(page, consoleUrl, file) {
  await page.goto(`${consoleUrl}/files?file=${file.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByTestId('file-delete').waitFor({ timeout: 120_000 });
  return page.getByTestId('file-sheet');
}

async function listRowText(page, consoleUrl, file, name) {
  await page.goto(`${consoleUrl}/files`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByPlaceholder('Search names, uploaders or digests…').fill(name);
  const row = page.getByRole('row').filter({ has: page.getByTestId(`file-open-${file.id}`) });
  await row.waitFor({ timeout: 120_000 });
  return row.innerText();
}

async function signIn(browser, consoleUrl, email, errors) {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

await withUiStack(
  async (consoleUrl) => {
    const P = await as('p.shah@harborpine.example');
    // The first base and source the admin may change, by each one's own detail.
    const firstEditable = async (list, path) => {
      for (const row of list) if ((await json(await fetch(`${kb}/v1/${path}/${row.id}`, { headers: P }))).canEdit) return row;
      return undefined;
    };
    const base = await firstEditable((await json(await fetch(`${kb}/v1/knowledge-bases?page=1&pageSize=50`, { headers: P }))).data, 'knowledge-bases');
    const source = await firstEditable((await json(await fetch(`${kb}/v1/sources?page=1&pageSize=50`, { headers: P }))).data, 'sources');
    const { scanned: scans, uploaded } = await scanMode(P);
    const file = await upload(P, 'uc-138.txt');
    const scanned = await upload(P, 'uc-138-read.txt');
    // The Scan filter shows only once the files' results differ, so one file is infected.
    const bad = await upload(P, 'uc-138-bad.txt', scans ? TEST_VIRUS : undefined);
    if (!scans) {
      await scanVerdict(P, scanned.id, 'clean');
      await scanVerdict(P, bad.id, 'infected');
    }
    const engine = (await json(await fetch(`${files}/v1/files/${scanned.id}`, { headers: P }))).scan.engine;
    if (!base || !source || !file) throw new Error(`setup: base ${!!base}, source ${!!source}, file ${!!file}`);

    const browser = await chromium.launch();
    const errors = [];
    const seen = {};
    const scanShown = {};
    const pages = {};
    try {
      for (const [who, email] of PEOPLE) {
        const H = await as(email);
        const flags = {
          base: await json(await fetch(`${kb}/v1/knowledge-bases/${base.id}`, { headers: H })),
          source: await json(await fetch(`${kb}/v1/sources/${source.id}`, { headers: H })),
          file: await json(await fetch(`${files}/v1/files/${file.id}`, { headers: H })),
        };
        const page = await signIn(browser, consoleUrl, email, errors);
        pages[who] = page;
        await page.goto(`${consoleUrl}/knowledge/${base.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('heading', { name: base.name }).first().waitFor({ timeout: 120_000 });
        const baseReadOnly = (await page.getByTestId('read-only').count()) > 0;
        await page.goto(`${consoleUrl}/integrations/sources/${source.id}?tab=settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('heading', { name: source.name }).first().waitFor({ timeout: 120_000 });
        const sourceReadOnly = (await page.getByTestId('read-only').count()) > 0;
        const sheet = await openSheet(page, consoleUrl, file);
        const fileDeleteOff = await page.getByTestId('file-delete').isDisabled();
        const sheetHeader = await sheet.locator('[data-slot="sheet-header"]').innerText();
        scanShown[who] = { sheetHeader, listRow: await listRowText(page, consoleUrl, file, 'uc-138.txt') };
        seen[who] = {
          base: { canEdit: flags.base.canEdit, readOnly: baseReadOnly },
          source: { canEdit: flags.source.canEdit, readOnly: sourceReadOnly },
          file: { canDelete: flags.file.canDelete, deleteOff: fileDeleteOff },
        };
      }
      const matches = (s) => s.base.readOnly === !s.base.canEdit && s.source.readOnly === !s.source.canEdit && s.file.deleteOff === !s.file.canDelete;
      check('each page follows the record’s own flags for each person', matches(seen.Priya) && matches(seen.Ravi), seen);
      check('the admin may change the base and the viewer may not, so the pages are tested both ways', seen.Priya.base.canEdit === true && seen.Ravi.base.canEdit === false, seen);
      const saysClean = (text) => /\bClean\b/.test(text) && !/not scanned/i.test(text);
      const saysNotScanned = (text) => /\bNot scanned\b/.test(text) && !/\bClean\b/.test(text);
      const saysMode = scans ? saysClean : saysNotScanned;
      check('a new file says "Not scanned" where files are not scanned and "Clean" where they are, never the other, in its sheet header and its Files row', PEOPLE.every(([who]) => saysMode(scanShown[who].sheetHeader) && saysMode(scanShown[who].listRow)), { scans, ...scanShown });

      const page = pages.Priya;
      const sheet = await openSheet(page, consoleUrl, scanned);
      const read = { sheetHeader: await sheet.locator('[data-slot="sheet-header"]').innerText(), sheet: await sheet.innerText() };
      read.listRow = await listRowText(page, consoleUrl, scanned, 'uc-138-read.txt');
      check('a file a scanner read says "Clean", never "Not scanned", in its sheet header, its details and its Files row', saysClean(read.sheetHeader) && saysClean(read.listRow) && read.sheet.includes(engine) && !/not scanned/i.test(read.sheet), { engine, ...read });

      await page.goto(`${consoleUrl}/files`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.locator('button[aria-haspopup="dialog"]').filter({ hasText: /^Scan$/ }).click();
      const choice = page.getByRole('option').filter({ hasText: /clean/i });
      const cleanWords = scans ? 'Clean' : 'Clean or not scanned';
      await choice.getByText(cleanWords, { exact: true }).waitFor({ timeout: 10_000 }).catch(() => undefined);
      const cleanChoice = (await choice.innerText()).replace(/\s+/g, ' ');
      await page.screenshot({ path: join(SHOTS, `files-scan-filter-${scans ? 'on' : 'off'}.png`) });
      await page.keyboard.press('Escape');
      check('the Scan filter offers "Clean or not scanned" only where files are not scanned, else "Clean"', cleanChoice.replace(/ ?\d+$/, '') === cleanWords, { scans, cleanChoice });
      await page.getByTestId('files-upload').click();
      const dialog = page.getByRole('dialog', { name: 'Upload files' });
      await dialog.locator('input[type="file"]').first().setInputFiles({ name: 'uc-138-dialog.txt', mimeType: 'text/plain', buffer: Buffer.from(`uc-138 dialog ${Date.now()}`) });
      await dialog.getByText(/Uploaded · /).first().waitFor({ timeout: 60_000 });
      const uploadText = await dialog.innerText();
      const otherLine = scans ? /not scanned/i : /scan clean|scanned (for malware )?before anyone/i;
      check('the upload dialog says "Uploaded · not scanned" and promises no scan where files are not scanned, and "Uploaded · scan clean" where they are', uploadText.includes(uploaded) && !otherLine.test(uploadText), { scans, uploadText });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
finish();
