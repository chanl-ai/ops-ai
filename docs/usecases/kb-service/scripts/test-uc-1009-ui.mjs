// uc-1009 an existing knowledge base re-indexes in a run a person can follow, and answers keep working, ui layer:
// docs/usecases/kb-service/an-existing-knowledge-base-re-indexes.md, story S6 (steps 8-10). A base is made through the API
// as the api layer makes it (a typed-text source split at headings with no table rows, three pages, one holding a late fee
// table). The builder then turns Table rows on in the source's Settings, follows Open Sync history to the run, and the
// base is asked the late fee question through the search route before, while and after the run. The Test sheet is not
// used: it posts to the base's query route, which a deployed-host run may not call. At 1440 and 390, screenshots saved.
// On a deployed host every name carries the run's prefix, and the source and the base are deleted before the sweep.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { KB_PORT, check, chromium, consoleSignIn, evidenceDir, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';

const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });
// kb-service sits beside agents-service on the host the run's stack answers on.
const agentsAt = new URL(T.agents);
const kb = T.deployed ? T.agents.replace(/\/agents$/, '/kb') : `${agentsAt.protocol}//${agentsAt.hostname}:${KB_PORT}`;
const SHOTS = evidenceDir('1009', 'screens');
const QUESTION = 'late fees FHA';
const LATE_FEES = [
  '## Late fees',
  '',
  'A payment is late after the 15th day of the month.',
  '',
  '| Loan type | Late fee |',
  '|---|---|',
  '| Conventional | 5 percent of the payment |',
  '| FHA | 4 percent of the payment |',
  '| VA | 4 percent of the payment |',
].join('\n');
const PAGES = [
  ['late-fees', 'Late fees', LATE_FEES],
  ['escrow-shortage', 'Escrow shortage', '## Escrow shortage\n\nA shortage under one month of escrow is spread over twelve payments.'],
  ['hardship-plans', 'Hardship plans', '## Hardship plans\n\nA borrower who lost income can ask the servicing desk for a three month repayment plan.'],
];
const tag = (name) => (T.prefix ? `${T.prefix}-${name}` : name);
// The edition is in each page's text: Files keeps one copy of the same bytes per team, so pages identical to another run's
// would share its file instead of being this run's own to delete.
const EDITION = T.prefix || Math.random().toString(36).slice(2, 8);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const armed = (p) => (p.catch(() => undefined), p);

const call = async (method, path, body) => {
  const res = await fetch(`${kb}${path}`, { method, headers: await T.headers(), ...(body ? { body: JSON.stringify(body) } : {}) });
  return { status: res.status, data: (await res.json().catch(() => ({}))).data };
};

/**
 * Whether any passage the late fee question returns is the late fee page at a version and says what FHA pays. Any passage
 * counts, not the first: once the table is a piece for each row, which row ranks first is the search's business.
 */
async function cited(baseId, itemId) {
  const found = (await call('POST', '/v1/knowledge-bases/search', { kbIds: [baseId], question: QUESTION })).data?.passages ?? [];
  return found.some((p) => p.itemId === itemId && Boolean(p.version) && (p.text ?? '').includes('FHA') && (p.text ?? '').includes('4 percent'));
}

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

const made = { base: undefined, source: undefined, run: undefined, files: [] };

/** Waits for the source's run to end; a run still going after a minute is cancelled, since a rebuilding source cannot be deleted. */
async function settle() {
  if (!made.source) return;
  for (let n = 0; n < 60; n++) {
    if (!(await call('GET', `/v1/sources/${made.source}`)).data?.running) return;
    await sleep(1000);
  }
  if (made.run) await call('POST', `/v1/sync-runs/${made.run}/cancel`);
  for (let n = 0; n < 30 && (await call('GET', `/v1/sources/${made.source}`)).data?.running; n++) await sleep(1000);
}

async function body(consoleUrl) {
  const browser = await chromium.launch();
  const errors = [];
  try {
    const base = (await call('POST', '/v1/knowledge-bases', { name: T.name('Mortgage servicing (uc-1009)', 'label'), owner: T.email, preset: 'raw' })).data;
    made.base = base.id;
    const src = (await call('POST', '/v1/sources', { type: 'text', name: T.name('Servicing handbook (uc-1009)', 'label'), kbIds: [base.id] })).data;
    made.source = src.id;
    // Taken out while the source is empty, so no run starts and the pages below are built without table rows.
    await call('PATCH', `/v1/sources/${src.id}`, { ingest: { strategies: src.ingest.strategies.filter((s) => s !== 'table_rows') } });
    const items = {};
    for (const [name, title, text] of PAGES) items[name] = (await call('POST', `/v1/sources/${src.id}/items`, { name: tag(name), title, text: `${text}\n\nEdition ${EDITION}.` })).data.item;
    for (const item of Object.values(items)) {
      let got = (await call('GET', `/v1/items/${item.id}`)).data;
      for (let n = 0; n < 120 && got?.status !== 'indexed'; n++) {
        await sleep(1000);
        got = (await call('GET', `/v1/items/${item.id}`)).data;
      }
      if (got?.fileId) made.files.push(got.fileId);
    }
    const fees = items['late-fees'];
    mkdirSync(SHOTS, { recursive: true });

    const page = await consoleSignIn(browser, consoleUrl, T.email, T.password, errors);
    page.setDefaultTimeout(60_000);
    // Each screen is photographed at both widths and read for sideways scroll: the page may not be wider than the phone.
    const shoot = async (name) => {
      const over = {};
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await page.setViewportSize({ width, height });
        await page.waitForTimeout(400);
        over[width] = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`) });
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
      return over;
    };
    const asked = [await cited(base.id, fees.id)];

    // 8 the source's Settings show Table rows off; turning it on and saving starts a rebuild the page names
    const rebuild = await step('8 turning Table rows on in the source settings starts a rebuild the page names', async () => {
      await page.goto(`${consoleUrl}/data/sources/${src.id}?tab=settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const rows = page.locator('#set-table-rows');
      await rows.waitFor({ timeout: 120_000 });
      const wasOff = (await rows.getAttribute('aria-checked')) === 'false';
      await rows.click();
      // Armed before the click: a click that fails leaves this to time out unseen, never to end the script from outside the step.
      const saving = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().endsWith(`/v1/sources/${src.id}`), { timeout: 60_000 }));
      await page.getByTestId('save-source-settings').click();
      const saved = await saving;
      const run = (await saved.json()).data?.rebuild ?? {};
      made.run = run.id;
      asked.push(await cited(base.id, fees.id));
      const notice = page.getByTestId('rebuild-notice');
      await notice.waitFor({ timeout: 30_000 });
      const said = (await notice.innerText()).replace(/\s+/g, ' ');
      const over = await shoot('uc-1009-settings-rebuild');
      check(
        '8 turning Table rows on in the source settings starts a rebuild the page names',
        wasOff && saved.status() === 200 && run.trigger === 'settings' && run.counts?.total === PAGES.length && /rebuilds 3 items/.test(said) && over[1440] <= 0 && over[390] <= 0,
        { wasOff, status: saved.status(), run, said, over },
      );
      return run;
    });

    // 9 Open Sync history opens the run: its trigger, Done, every page rebuilt
    await step('9 Open Sync history opens the run, which ends Done with every page rebuilt', async () => {
      await page.getByTestId('rebuild-notice').getByRole('link', { name: 'Open Sync history' }).click();
      const sheet = page.getByTestId('run-sheet');
      await sheet.waitFor({ timeout: 60_000 });
      const read = async () => (await sheet.innerText().catch(() => '')).replace(/\s+/g, ' ');
      let text = await read();
      // A question asked on every look at the run while it goes.
      for (let n = 0; n < 120 && !/\bDone\b(?! with)/.test(text); n++) {
        asked.push(await cited(base.id, fees.id));
        await sleep(1000);
        text = await read();
      }
      const over = await shoot('uc-1009-run');
      check(
        '9 Open Sync history opens the run, which ends Done with every page rebuilt',
        /Settings changed/.test(text) && /\bDone\b(?! with)/.test(text) && /To rebuild 3\b/.test(text) && /Rebuilt 3\b/.test(text) && over[1440] <= 0 && over[390] <= 0,
        { text: text.slice(0, 500), over, run: rebuild?.id },
      );
    });

    // 10 the base answered with a cited passage before, while and after the run, and the console showed no error
    await step('10 the base answered with a cited passage before, while and after the run, with no page error', async () => {
      asked.push(await cited(base.id, fees.id));
      check('10 the base answered with a cited passage before, while and after the run, with no page error', asked.length >= 3 && asked.every(Boolean) && errors.length === 0, { asked, errors: errors.slice(0, 3) });
    });
  } finally {
    await browser.close();
    await settle();
    // The source and the base go first: a file Files still holds for a source cannot be deleted. Then the pages' files.
    const gone = [];
    if (made.source) gone.push((await call('DELETE', `/v1/sources/${made.source}`)).status);
    if (made.base) gone.push((await call('DELETE', `/v1/knowledge-bases/${made.base}`)).status);
    for (const id of made.files) gone.push((await fetch(`${T.files}/v1/files/${id}`, { method: 'DELETE', headers: await T.headers() })).status);
    check('10b the source, the base and the files of its pages are deleted, none left in use', gone.length === 2 + PAGES.length && gone.every((s) => s === 204 || s === 404), { gone });
  }
}

try {
  await withUiStack(body, { platform: true });
} finally {
  // Runs whether the checks passed or not: deletes the prefix's files in Files, the pages' files among them.
  T.cleanUp();
}

finish();
