// uc-1320 A masking team never reads a real number from a document, ui layer:
// docs/usecases/files-and-documents/a-masking-team-never-reads-a-real-number.md. The demo stack with platform sign-in.
// James (builder, team_ops) uploads the clinic letter and the freight invoice, whose team masks personal data as every
// team does until it turns that off, and opens each file's Text tab at 1440 and at 390 wide. The letter's sentence is
// on the page; the phone number, the social security number and the account number are not, and a placeholder stands
// where each was. The Preview is not opened: a page image is a picture of the page and is not masked.
// He then lets the model propose the invoice's fields and opens its Fields tab: the read has no saved document type, so
// the tab shows one empty state that says values are hidden for him and offers Extract. It holds no word of the model's
// or the document's, no field to rename and nothing to save. The list beside the file on its own page says the same.
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative } from 'node:path';

import { DOCUMENTS_PORT, FILES_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

import { JAMES, PASSWORD, as } from '../../lib/workflow_ui.mjs';

const files = `http://127.0.0.1:${FILES_PORT}`;
const documents = `http://127.0.0.1:${DOCUMENTS_PORT}`;
const SHOTS = evidenceDir('1320', 'screens');
const LETTER = 'clinic-letter.pdf';
const INVOICE = 'freight-invoice.pdf';
// What the team must not read, and a sentence that is not personal data.
const REAL = ['555-0148', '123-45-6789', '000123456789'];
const SENTENCE = 'Next visit in March';
// What stands on the page where a value was: a phone number and a social security number on the letter, an account
// number on the invoice.
const PLACEHOLDERS = { [LETTER]: ['[phone]', '[SSN]'], [INVOICE]: ['[account]'] };
const LABELS = { [LETTER]: ['Phone', 'SSN', SENTENCE], [INVOICE]: ['Account number', 'Carrier'] };

// What the scripted model proposes for the invoice and reads by it: a name, two keys and two labels in marked words no
// page of the console prints, the carrier as printed and the account number.
const CARRIER = 'Bluewater Freight Lines';
const PROPOSED = {
  name: 'Zq marked freight note',
  fields: [
    { key: 'zq_marked_carrier', label: 'Zq marked label one', type: 'text', description: 'zq marked description' },
    { key: 'zq_marked_account', label: 'Zq marked label two', type: 'text' },
  ],
};
const READ = { zq_marked_carrier: { value: CARRIER, quote: `Carrier ${CARRIER}`, page: 1 }, zq_marked_account: { value: REAL[2], quote: REAL[2], page: 1 } };
// Nothing of these may be in the panel a masked member reads: the model's words, the carrier and the three values.
const HIDDEN = [/zq/i, /bluewater/i, ...REAL.map((value) => new RegExp(value))];
// What a masked member is answered of a read with no saved document type, and what the Fields tab then says.
const ENVELOPE = ['id', 'revision', 'fileId', 'status', 'error', 'readPages', 'pagesRead', 'readingTier', 'valuesHidden'];
const HIDDEN_TITLE = 'Values are hidden for you';
const HIDDEN_WORDS = 'Your team hides personal data, and this read has no document type to say which fields hold it. Extract again and choose a document type.';
// Nothing of a proposal may be drawn: no panel of proposed fields, no name to edit, no save form.
const NOT_DRAWN = ['proposed-read', 'proposed-read-hidden', 'proposed-field', 'proposed-field-name', 'proposed-type-name', 'save-document-type'];
// The demo's scripted model, with the invoice's proposal and its read ahead of the demo's own rules.
const DEMO = JSON.parse(readFileSync(join(ROOT, 'services/models-service/seed/demo-fake-openai/script.json'), 'utf8'));
const RULES_DIR = mkdtempSync(join(tmpdir(), 'uc-1320-model-'));
const PROPOSE_RULES = [
  { when: '^Fields:.*- zq_marked_carrier \\(', tool: 'final_result', arguments: READ },
  { when: '^Document:.*Freight invoice', tool: 'final_result', arguments: PROPOSED },
];
writeFileSync(join(RULES_DIR, 'script.json'), JSON.stringify({ ...DEMO, rules: [...PROPOSE_RULES, ...(DEMO.rules ?? [])] }));

// Both files, drawn by the module the api layer imports, so the two layers read the same bytes.
const drawn = mkdtempSync(join(tmpdir(), 'uc-1320-'));
execFileSync('uv', ['run', '--quiet', 'python', join(ROOT, 'docs/usecases/lib/masked_documents.py'), drawn], { cwd: ROOT });

const data = async (r) => {
  const body = await r.json().catch(() => ({}));
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};

/** A person's upload, as the Files page makes it: a ticket, the bytes, then complete. */
async function upload(headers, name, body) {
  const ticket = await data(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers, body: JSON.stringify({ name, size: body.length, mime: 'application/pdf', purpose: 'case_attachment' }) }));
  const put = await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...headers, ...ticket.headers }, body });
  if (put.status !== 204) throw new Error(`setup: the upload of ${name} answered ${put.status}`);
  return (await data(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers }))).file;
}

// The page a failed step leaves on screen is kept beside the run's other shots.
let current;
async function step(name, body) {
  try {
    await body();
  } catch (e) {
    mkdirSync(SHOTS, { recursive: true });
    if (current) await current.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => undefined);
    check(name, false, String(e).slice(0, 400));
  }
}

try {
await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await as(JAMES);
      const ids = {};
      for (const name of [LETTER, INVOICE]) ids[name] = (await upload(james, name, readFileSync(join(drawn, name)))).id;
      // The layout the Text tab draws, read once here so the page has it; a person is served it masked.
      const layouts = {};
      for (const name of [LETTER, INVOICE]) layouts[name] = JSON.stringify(await data(await fetch(`${documents}/v1/documents/layout`, { method: 'POST', headers: james, body: JSON.stringify({ fileId: ids[name] }) })));
      const served = REAL.filter((value) => Object.values(layouts).some((layout) => layout.includes(value)));
      check('1 both files are uploaded and read, and the layout the member is served holds none of the three values', served.length === 0 && layouts[LETTER].includes(SENTENCE), { served });

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      current = page;
      let n = 2;
      for (const name of [LETTER, INVOICE]) {
        for (const [width, height] of [[1440, 1000], [390, 844]]) {
          const title = `${n++} at ${width} wide the Text tab of ${name} shows its words, a placeholder for each value, and no real number`;
          await step(title, async () => {
            await page.setViewportSize({ width, height });
            await page.goto(`${consoleUrl}/data/files/${ids[name]}/text`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await page.getByTestId('file-text-page').first().waitFor({ timeout: 120_000 });
            const text = (await page.locator('body').innerText()).replace(/\s+/g, ' ');
            const shown = REAL.filter((value) => text.includes(value));
            const missing = [...LABELS[name], ...PLACEHOLDERS[name]].filter((word) => !text.includes(word));
            const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
            check(title, shown.length === 0 && missing.length === 0 && !sideways, { shown, missing, sideways, text: text.slice(0, 400) });
          });
        }
      }

      // The member lets the model propose the invoice's fields, as the Read dialog does. What the page then shows is
      // the check; a read that did not come back done, as its envelope alone with its values hidden, is a broken setup.
      const asked = await fetch(`${documents}/v1/documents/extractions`, { method: 'POST', headers: james, body: JSON.stringify({ fileId: ids[INVOICE], read: 'propose', ocr: false }) });
      const answer = await asked.text();
      const read = (() => { try { return JSON.parse(answer).data ?? {}; } catch { return {}; } })();
      const made = { answered: asked.status, status: read.status, valuesHidden: read.valuesHidden, beyond: Object.keys(read).filter((key) => !ENVELOPE.includes(key)), leaked: HIDDEN.filter((word) => word.test(answer)).map(String), error: read.error };
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        const title = `${n++} at ${width} wide a proposed read of ${INVOICE} shows the masked member one empty state, that its values are hidden, with Extract and no field, name or save form`;
        await step(title, async () => {
          if (made.status !== 'done' || made.valuesHidden !== true || made.beyond.length || made.leaked.length) throw new Error(`setup: the proposing read is ${JSON.stringify(made)}`);
          await page.setViewportSize({ width, height });
          await page.goto(`${consoleUrl}/data/files/${ids[INVOICE]}/fields`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const panel = page.getByTestId('file-values-hidden').first();
          await panel.waitFor({ timeout: 120_000 });
          const text = (await panel.innerText()).replace(/\s+/g, ' ');
          const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ');
          const says = { title: text.includes(HIDDEN_TITLE), words: text.includes(HIDDEN_WORDS), extract: await panel.getByRole('button', { name: 'Extract', exact: true }).count() };
          const drawn = Object.fromEntries(await Promise.all(NOT_DRAWN.map(async (id) => [id, await page.getByTestId(id).count()])));
          const inputs = await panel.locator('input, textarea, [contenteditable="true"]').count();
          const leaked = HIDDEN.filter((word) => word.test(body)).map(String);
          const noFields = /No fields were read/i.test(body);
          const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
          check(title, says.title && says.words && says.extract === 1 && Object.values(drawn).every((count) => count === 0) && inputs === 0 && leaked.length === 0 && !noFields && !sideways, { says, drawn, inputs, leaked, 'says no fields were read': noFields, sideways, text: text.slice(0, 300) });
        });
      }

      // The file's own page draws the same read as a list beside the file: it says the same, never that no fields were read.
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        const title = `${n++} at ${width} wide the list beside ${INVOICE} on its own page says the read's values are hidden, never that no fields were read`;
        await step(title, async () => {
          if (made.status !== 'done' || made.valuesHidden !== true) throw new Error(`setup: the proposing read is ${JSON.stringify(made)}`);
          await page.setViewportSize({ width, height });
          await page.goto(`${consoleUrl}/data/files/${ids[INVOICE]}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const side = page.getByTestId('file-values-hidden').first();
          await side.waitFor({ timeout: 120_000 });
          const text = (await side.innerText()).replace(/\s+/g, ' ');
          const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ');
          const drawn = { 'file-no-fields': await page.getByTestId('file-no-fields').count(), 'file-field-list': await page.getByTestId('file-field-list').count() };
          const leaked = HIDDEN.filter((word) => word.test(body)).map(String);
          const noFields = /No fields were read/i.test(body);
          const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
          check(title, text.includes(HIDDEN_TITLE) && Object.values(drawn).every((count) => count === 0) && leaked.length === 0 && !noFields && !sideways, { drawn, leaked, 'says no fields were read': noFields, sideways, text: text.slice(0, 300) });
        });
      }

      // The letter's Text tab at both widths, for the page's figures.
      await shootBothWidths(page, 'files-and-documents', 'masked-text-tab', async () => {
        await page.goto(`${consoleUrl}/data/files/${ids[LETTER]}/text`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('file-text-page').first().waitFor({ timeout: 120_000 });
      });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: relative(ROOT, RULES_DIR) },
);
} finally {
  rmSync(RULES_DIR, { recursive: true, force: true });
}
finish();
