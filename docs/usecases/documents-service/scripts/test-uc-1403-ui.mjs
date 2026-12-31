// uc-1403 Try a document type before you save it, ui layer:
// docs/usecases/files-and-documents/try-a-document-type-before-saving.md. The demo stack with platform sign-in and the
// two offer letters' fake model. James (builder) reads the first letter with version 1, changes the instructions on the
// edit page and tries them on both letters before saving.
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { DOCUMENTS_PORT, FILES_PORT, PLATFORM_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

import { JAMES, PASSWORD, as } from '../../lib/workflow_ui.mjs';

const files = `http://127.0.0.1:${FILES_PORT}`;
const documents = `http://127.0.0.1:${DOCUMENTS_PORT}`;
const TYPE = 'offer_letter';
const SHOTS = evidenceDir('1403', 'screens');
const TOLD = 'The borrower is the company the loan is for, not the person the letter is addressed to.';
const FIELDS = [
  { key: 'borrower', label: 'Borrower', type: 'text' },
  { key: 'amount', label: 'Loan amount', type: 'money' },
];
// The letters are the page's own files, so the console and the SDK steps read the same text.
const story = readFileSync(join(ROOT, 'docs/usecases/files-and-documents/try-a-document-type-before-saving.md'), 'utf8');
const letter = (name) => Buffer.from(story.split(`title="${name}"\n`)[1].split('```')[0]);

const data = async (r) => {
  const body = await r.json().catch(() => ({}));
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};

async function upload(headers, name) {
  const body = letter(name);
  const ticket = await data(await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers, body: JSON.stringify({ name, size: body.length, mime: 'text/plain', purpose: 'case_attachment' }) }));
  const put = await fetch(new URL(ticket.uploadUrl, files).toString(), { method: 'PUT', headers: { ...headers, ...ticket.headers }, body });
  if (put.status !== 204) throw new Error(`setup: the upload of ${name} answered ${put.status}`);
  return (await data(await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers }))).file;
}

// The page a failed step leaves on screen is kept beside the run's other shots.
let current;
const shot = async (name) => {
  mkdirSync(SHOTS, { recursive: true });
  await current.waitForTimeout(400);
  await current.screenshot({ path: join(SHOTS, `${name}.png`) });
};
async function step(name, body) {
  try {
    const [ok, detail] = await body();
    check(name, ok, detail);
  } catch (e) {
    if (current) await shot(`failed-${name.split(' ')[0]}`).catch(() => undefined);
    check(name, false, String(e).slice(0, 400));
  }
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      // A policy change refuses every older token, so James signs in after it.
      const shown = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/aiStepsMaskPersonalData`, { method: 'PUT', headers: await as(JAMES), body: JSON.stringify({ value: false }) });
      if (!shown.ok) throw new Error(`setup: the team's policy answered ${shown.status}`);
      const james = await as(JAMES);
      await data(await fetch(`${documents}/v1/document-types`, { method: 'POST', headers: james, body: JSON.stringify({ id: TYPE, name: 'Offer letter', fields: FIELDS }) }));
      const bakery = await upload(james, 'alder-street-offer.txt');
      const cycles = await upload(james, 'northline-offer.txt');
      const stored = await data(await fetch(`${documents}/v1/documents/extractions`, { method: 'POST', headers: james, body: JSON.stringify({ fileId: bakery.id, documentTypeId: TYPE }) }));
      if (stored.fields?.borrower?.value !== 'Marisol Quintero') throw new Error(`setup: version 1 read ${JSON.stringify(stored.fields).slice(0, 300)}`);

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      current = page;
      await page.setViewportSize({ width: 1440, height: 1000 });
      const started = [];
      page.on('request', (r) => {
        if (r.method() === 'POST' && /\/tries$/.test(new URL(r.url()).pathname)) started.push(r.url());
      });
      const sheet = page.getByTestId('try-sheet');
      const text = async (at) => (await at.innerText()).replace(/\s+/g, ' ');

      await step('1 Try is off until something on the edit page changes', async () => {
        await page.goto(`${consoleUrl}/data/document-types/${TYPE}/edit`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('type-editor').waitFor({ timeout: 120_000 });
        const before = await page.getByTestId('try-type').isDisabled();
        await page.getByLabel('What every read is told').fill(TOLD);
        const after = await page.getByTestId('try-type').isEnabled();
        return [before && after, { offBefore: before, onAfter: after }];
      });

      await step('2 the letter the type has read comes first and says so', async () => {
        await page.getByTestId('try-type').click();
        await sheet.getByRole('button', { name: /Add file/ }).click();
        const first = page.getByRole('option').first();
        await first.filter({ hasText: bakery.name }).waitFor();
        const said = await text(first);
        await shot('choose');
        return [/Read by this type/.test(said), { first: said }];
      });

      await step('3 the cost is shown before anything runs', async () => {
        await page.getByRole('option', { name: new RegExp(bakery.name) }).first().click();
        const second = page.getByRole('option', { name: new RegExp(cycles.name) }).first();
        if (!(await second.count())) await sheet.getByRole('button', { name: /Add file/ }).click();
        await second.click();
        await page.keyboard.press('Escape');
        await page.getByTestId('try-cost').filter({ hasText: '4 to 16 model calls' }).waitFor();
        const cost = await text(page.getByTestId('try-cost'));
        return [started.length === 0 && /about \$\d\S* to \$\d/.test(cost), { cost, started: started.length }];
      });

      await step('4 the result shows the value held now beside the value the change reads', async () => {
        await page.getByTestId('try-run').click();
        await page.getByTestId('try-status').filter({ hasText: '1 value changes in 1 of 2 files. 1 file read for the first time.' }).waitFor({ timeout: 120_000 });
        const borrower = await text(page.getByTestId('tried-borrower'));
        const amount = await text(page.getByTestId('tried-amount'));
        await shot('result');
        return [started.length === 1 && /Changed Marisol Quintero Alder Street Bakery LLC/.test(borrower) && !/Changed/.test(amount), { borrower, amount, started: started.length }];
      });

      await step('5 a letter read for the first time has nothing beside its values', async () => {
        await page.getByTestId(`try-file-${cycles.id}`).click();
        await page.getByTestId('tried-borrower').filter({ hasText: 'Northline Cycles LLC' }).waitFor();
        const heads = await page.getByTestId('tried-values').getByRole('columnheader').allInnerTexts();
        await shot('first-read');
        return [!heads.includes('Now') && heads.includes('With your changes'), { heads }];
      });

      await step('6 the try is still there on a phone after the page changed, says so, and saved nothing', async () => {
        await page.keyboard.press('Escape');
        await sheet.waitFor({ state: 'detached' });
        await page.setViewportSize({ width: 390, height: 844 });
        await page.getByLabel('What every read is told').fill(`${TOLD} Leave out titles.`);
        await page.getByTestId('try-type').click();
        await page.getByTestId('try-stale').waitFor();
        const value = page.getByTestId('tried-borrower').getByText('Alder Street Bakery LLC').first();
        // The panel slides in, so its place is read until it is on screen or five seconds have passed.
        let box = null;
        let onScreen = false;
        for (let i = 0; i < 50 && !onScreen; i++) {
          box = await value.boundingBox();
          onScreen = Boolean(box) && box.x >= 0 && box.x + box.width <= 390;
          if (!onScreen) await page.waitForTimeout(100);
        }
        await shot('phone');
        const type = await data(await fetch(`${documents}/v1/document-types/${TYPE}`, { headers: james }));
        const kept = await data(await fetch(`${documents}/v1/documents/extractions/${stored.id}`, { headers: james }));
        return [onScreen && type.latestVersion === 1 && kept.fields.borrower.value === 'Marisol Quintero', { onScreen, box, version: type.latestVersion, stored: kept.fields.borrower.value }];
      });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { demo: true, platform: true, fakeModelRules: 'services/documents-service/tests/fixtures/offer-letters-fake-model' },
);
finish();
