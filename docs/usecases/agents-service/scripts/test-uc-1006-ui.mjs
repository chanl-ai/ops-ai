// uc-1006 a document read lists every field in its order with a mark for how it was read, ui layer:
// docs/usecases/agents-service/a-document-read-lists-every-field.md. The run's own stack with the documents fixtures'
// fake model, which answers the dock invoice (docs/usecases/lib/dock_invoice.py): an invoice number, four line items and
// a total. James uploads it, makes its type when missing and reads it, then opens the file's Preview and Fields tabs at
// 1440 and the Fields tab at 390. Step 4, a judged field in Human Tasks, is Open: no demo workflow reads a list and the
// fake model has no answer for two disagreeing readers.
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { DOCUMENTS_PORT, FILES_PORT, PLATFORM_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const files = `http://127.0.0.1:${FILES_PORT}`;
const documents = `http://127.0.0.1:${DOCUMENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('1006', 'screens');
// The invoice's text and type, as docs/usecases/lib/dock_invoice.py holds them: the fake model answers what its text names.
const TEXT = ['Invoice DOCKFEE-2041', 'Pallet storage 4.50', 'Forklift hire 4.50', 'Cold room surcharge 4.50', 'Customs hold 4.50', 'Total 18.00'].join('\n');
const FIELDS = [
  { key: 'invoice', type: 'text', required: true },
  { key: 'line_items', type: 'list', label: 'Line items', fields: [{ key: 'description', type: 'text' }, { key: 'amount', type: 'money' }] },
  { key: 'total', type: 'money', required: true },
];

// The fake model's answer for that text (docs/usecases/lib/dock_invoice.py READ): four rows of two cells each.
const ROWS = [['Pallet storage', 'Pallet storage 4.50'], ['Forklift hire', 'Forklift hire 4.50'], ['Cold room surcharge', 'Cold room surcharge 4.50'], ['Customs hold', 'Customs hold 4.50']];
const READ = {
  invoice: { value: 'DOCKFEE-2041', quote: 'Invoice DOCKFEE-2041', page: 1 },
  line_items: { rows: ROWS.map(([description, quote]) => ({ quote, page: 1, cells: { description, amount: '4.50' } })) },
  total: { value: '18.00', quote: 'Total 18.00', page: 1 },
};

/** The documents fixtures' fake-model rules with the dock invoice's answer added, written to a folder of its own. */
function rulesWithDockInvoice() {
  const shared = join(ROOT, 'services/documents-service/tests/fixtures/fake-model');
  const rules = JSON.parse(readFileSync(join(shared, 'script.json'), 'utf8'));
  rules.rules.push({ when: '^Fields:.*DOCKFEE-2041', tool: 'final_result', arguments: READ });
  const into = mkdtempSync(join(tmpdir(), 'uc1006-rules-'));
  writeFileSync(join(into, 'script.json'), JSON.stringify(rules));
  return into;
}

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const data = async (r) => {
  const body = await r.json().catch(() => ({}));
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};

/** The test ids of the rows on the page, top to bottom, that start with `prefix`. */
const orderOf = (page, prefix) => page.locator(`[data-testid^="${prefix}"]`).evaluateAll((els) => els.map((e) => e.getAttribute('data-testid')));

await withUiStack(
  async (consoleUrl) => {
    const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
    const body = Buffer.from(TEXT);
    const ticket = await data(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'dock-invoice.txt', size: body.length, mime: 'text/plain', purpose: 'case_attachment' }) }));
    await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...J, ...ticket.headers, 'Content-Type': 'text/plain' }, body });
    const { file } = await data(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers: J }));
    // The type is made once; 409 is the type already there.
    const made = await fetch(`${documents}/v1/document-types`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ id: 'dock_invoice', name: 'Dock invoice', fields: FIELDS }) });
    const read = await data(await fetch(`${documents}/v1/documents/extractions`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ fileId: file.id, documentTypeId: 'dock_invoice' }) }));
    const rows = read.records?.[0]?.fields?.line_items?.rows ?? read.fields?.line_items?.rows ?? [];
    check('1 the dock invoice is read with a list of four line items', [201, 409].includes(made.status) && read.status === 'done' && rows.length === 4, { type: made.status, status: read.status, rows: rows.length });

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      mkdirSync(SHOTS, { recursive: true });

      // Step 2: the Fields tab lists the type's fields in its order, the list under its heading with each row's cells.
      await page.goto(`${consoleUrl}/data/files/${file.id}/fields`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('document-read').waitFor({ timeout: 120_000 });
      const order = await orderOf(page, 'read-');
      const at = (id) => order.findIndex((t) => t === id);
      const heading = at('read-list-0-line_items');
      const lastRow = at('read-row-0-line_items[3]');
      const total = at('read-field-0-total');
      const headingText = await page.getByTestId('read-list-0-line_items').innerText();
      const cell = await page.getByTestId('read-field-0-line_items[0].amount').innerText();
      await page.screenshot({ path: join(SHOTS, 'fields-1440.png'), fullPage: true });
      // The Preview tab beside the page lists the same fields in the same order.
      await page.goto(`${consoleUrl}/data/files/${file.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('file-field-list').waitFor({ timeout: 120_000 });
      const side = await orderOf(page, 'side-');
      const sideAt = (id) => side.findIndex((t) => t === id);
      check(
        '2 the Fields and Preview tabs list the invoice, then the line items with their four rows, then the total',
        at('read-field-0-invoice') >= 0 && at('read-field-0-invoice') < heading && heading >= 0 && lastRow > heading && total > lastRow && /4 rows/.test(headingText) && /4\.50/.test(cell) && sideAt('side-field-invoice') >= 0 && sideAt('side-field-invoice') < sideAt('side-list-line_items') && sideAt('side-list-line_items') < sideAt('side-field-total'),
        { order, side, headingText, cell },
      );

      // Step 3: at phone width the page does not scroll sideways and the list still has its rows.
      await page.setViewportSize({ width: 390, height: 900 });
      await page.goto(`${consoleUrl}/data/files/${file.id}/fields`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('document-read').waitFor({ timeout: 120_000 });
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      const rowsShown = await page.locator('[data-testid^="read-row-0-line_items["]').count();
      await page.screenshot({ path: join(SHOTS, 'fields-390.png'), fullPage: true });
      check('3 at 390 wide the Fields tab does not scroll sideways and shows the four rows', wide <= 0 && rowsShown === 4, { wide, rowsShown });

      // Step 4 is Open: a read with a judged field in Human Tasks has no fixture yet.
      check('no page error', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { demo: true, platform: true, fakeModelRules: rulesWithDockInvoice() },
);
finish();
