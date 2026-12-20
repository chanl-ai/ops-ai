// uc-1002 A filled-in form is read without asking the model, ui layer:
// docs/usecases/files-and-documents/read-a-filled-form-without-the-model.md. The demo stack with platform sign-in.
// James (builder) uploads the enrolment form to Files and has it read into its eight fields, then opens the file's
// Preview. A value that was typed into the form says "Form field" and the field's name where a value read from the page
// would show its quote; he selects the policy number at 1440 and at 390 wide and sees the same. The form's answers sit
// in its form dictionary with no appearance streams, so only a read that takes them from the form's own fields shows
// them.
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { DOCUMENTS_PORT, FILES_PORT, PLATFORM_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

import { JAMES, PASSWORD, as } from '../../lib/workflow_ui.mjs';

const files = `http://127.0.0.1:${FILES_PORT}`;
const documents = `http://127.0.0.1:${DOCUMENTS_PORT}`;
const FORM = join(ROOT, 'packages/ops_ingest/tests/fixtures/form.pdf');
const NAME = 'harborpine-enrolment-form.pdf';
const SHOTS = evidenceDir('1002', 'screens');
// What was typed into each of the form's eight fields. Dates and the checkbox are shown in the console's own words, so
// only the text fields are matched by value.
const TYPED = {
  form_id: 'WX-4471-B',
  full_name: 'Marisol Okonkwo-Reyes',
  date_of_birth: '1987-03-14',
  policy_number: 'PL-90385217',
  phone: '+1 415 555 0142',
  email: 'm.okonkwo@example.org',
  received_date: '2026-02-19',
  consent: true,
};
const TEXT_FIELDS = ['form_id', 'full_name', 'policy_number', 'phone', 'email'];
const KINDS = { date_of_birth: 'date', received_date: 'date', consent: 'boolean' };
const FIELDS = Object.keys(TYPED).map((key) => ({ key, type: KINDS[key] ?? 'text' }));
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

/**
 * The team shows personal data in full. A team that sets nothing sees it masked, and a masked phone and email would hide
 * whether each value came from the form; this case proves the source. A policy change refuses every older token, so
 * James signs in after it.
 */
async function showPersonalData() {
  const headers = await as(JAMES);
  return fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/aiStepsMaskPersonalData`, { method: 'PUT', headers, body: JSON.stringify({ value: false }) });
}

/** The read the Extract action makes: the file into the named fields, no document type. */
async function readForm(headers, fileId) {
  return data(await fetch(`${documents}/v1/documents/extractions`, { method: 'POST', headers, body: JSON.stringify({ fileId, fields: FIELDS, ocr: false }) }));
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

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const shown = await showPersonalData();
      check('0 the team shows personal data in full, so a value read is the value typed', shown.ok, `answered ${shown.status}`);
      const james = await as(JAMES);
      const file = await upload(james, NAME, readFileSync(FORM));
      const done = await readForm(james, file.id);
      const ready = done.status === 'done' && done.path === 'form';
      check('1 the form is read by its own fields, so the read took the form path', ready, { status: done.status, path: done.path, error: done.error });
      if (!ready) throw new Error('setup: the form was not read from its fields, so the console has no form values to show');

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      current = page;
      await page.goto(`${consoleUrl}/data/files/${file.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('file-field-list').waitFor({ timeout: 120_000 });
      const row = (key) => page.getByTestId(`side-field-${key}`);
      const text = async (key) => (await row(key).innerText()).replace(/\s+/g, ' ');

      await step('2 all eight fields are listed, the typed text values shown and each marked Form field', async () => {
        const shown = {};
        for (const key of Object.keys(TYPED)) shown[key] = await text(key);
        const unmarked = Object.keys(TYPED).filter((key) => !/Form field/.test(shown[key]));
        const wrong = TEXT_FIELDS.filter((key) => !shown[key].includes(TYPED[key]));
        check('2 all eight fields are listed, the typed text values shown and each marked Form field', unmarked.length === 0 && wrong.length === 0, { unmarked, wrong, shown });
      });

      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        const name = `3 at ${width} wide the selected policy number says Form field and its name, with no quote`;
        await step(name, async () => {
          await page.setViewportSize({ width, height });
          await row('policy_number').click();
          await page.waitForFunction(() => document.querySelector('[data-testid="side-field-policy_number"]')?.getAttribute('aria-pressed') === 'true');
          const policy = await text('policy_number');
          const quoted = [];
          for (const key of Object.keys(TYPED)) if (/[“”]/.test(await text(key))) quoted.push(key);
          const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
          check(name, /Form field: policy_number/.test(policy) && quoted.length === 0 && !sideways, { policy, quoted, sideways });
        });
      }

      // The selected row at both widths, for the page's figures.
      await shootBothWidths(page, 'files-and-documents', 'read-a-filled-form', async () => {
        await row('policy_number').click();
        await page.waitForTimeout(300);
      });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);
finish();
