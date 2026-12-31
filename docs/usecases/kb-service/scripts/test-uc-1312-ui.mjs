// uc-1312 bring in Confluence and keep it current, ui layer:
// docs/usecases/knowledge/bring-in-confluence-and-keep-it-current.md, steps 1 to 4. The fake apps run as a dev stack
// runs them, and the built-in Confluence plugin runs in the stack's tools-service against the fake site. Security
// allows the fakes' addresses through the API, as the api layer proved it. Confluence starts off for the team: Priya,
// the team admin, turns it on inside Add data source > Connect an app with the site's address, email and API token,
// and goes on to pick a space and create the source without leaving the base. James, a builder, then reads the
// items, asks the Playground and syncs. The edit at the site is made through the fakes' control route, as
// `make fake-apps APP=confluence DO=edit` makes it.
import { KB_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

import { allowFakes, startFakes } from '../../lib/stack_fakes.mjs';
import { openResult } from '../../lib/test_panel.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const PRIYA = 'p.shah@harborpine.example';
const JAMES = 'j.richardson@harborpine.example';
const PLUGIN = 'opsai.confluence';
const APP_NAME = 'Confluence';
const FAKE = 'confluence';
const TAG = Math.random().toString(36).slice(2, 6);
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

const fakes = await startFakes(FAKE);
// The site's address, an account's email and its API token: what `make fake-apps` prints for a person to enter.
const site = fakes.info[FAKE];
const siteHost = new URL(site.siteUrl).hostname;

/** A person signed in on the console's own sign-in page, in a context of their own. */
async function signedIn(browser, consoleUrl, email, errors) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

/** Whether what `shown` finds is drawn inside a screen 390 wide; the page is back at 1440 afterwards. */
async function fitsAt390(page, shown) {
  await page.setViewportSize({ width: 390, height: 844 });
  await shown.waitFor({ timeout: 60_000 }).catch(() => undefined);
  await shown.scrollIntoViewIfNeeded({ timeout: 5_000 }).catch(() => undefined);
  const box = await shown.boundingBox().catch(() => null);
  await page.setViewportSize({ width: 1440, height: 900 });
  return { ok: !!box && box.width > 0 && box.x >= 0 && box.x + box.width <= 390, box };
}

try {
  await withUiStack(
    async (consoleUrl) => {
      // The team's set-up before anyone connects: Security allows the fakes' names and their private range.
      const allowed = await allowFakes(fakes.info, { Authorization: `Bearer ${await tokenFor('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security' });

      const browser = await chromium.launch();
      const errors = [];
      try {
        // Step 1: from a base, Connect an app shows Confluence off; the admin turns it on with the address, email and
        // API token. The form closes on a passing test and the same dialog goes on to Set it up.
        const admin = await signedIn(browser, consoleUrl, PRIYA, errors);
        await admin.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByRole('button', { name: 'New knowledge base' }).first().click({ timeout: 120_000 });
        await admin.getByLabel('Name').fill(`Loan policies ${TAG}`);
        const made = armed(admin.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
        await admin.getByTestId('kb-create').click();
        const kbId = (await (await made).json()).data.id;
        await admin.waitForURL(`**/knowledge/${kbId}**`, { timeout: 60_000 });
        await admin.getByTestId('kb-add-source').first().click({ timeout: 60_000 });
        await admin.getByTestId('kb-add-apps').click();
        const add = admin.getByTestId('add-source-wizard');
        await add.getByTestId('connect-app-search').fill(APP_NAME, { timeout: 60_000 });
        const row = add.locator(`[data-testid^="connect-app-row-${PLUGIN}/"]`);
        await row.waitFor({ timeout: 60_000 });
        const offRow = (await row.innerText()).replace(/\s+/g, ' ');
        await row.getByRole('button', { name: 'Turn on' }).click();
        const form = admin.getByTestId('connect-dialog');
        await form.getByLabel(/Confluence address/).first().fill(site.siteUrl, { timeout: 60_000 });
        await form.locator('#account-username').fill(site.email);
        await form.locator('#account-password').fill(site.token);
        const saving = armed(admin.waitForResponse((r) => r.request().method() === 'PUT' && /\/v1\/apps\/[^/]+\/team$/.test(new URL(r.url()).pathname), { timeout: 60_000 }));
        const testing = armed(admin.waitForResponse((r) => r.request().method() === 'POST' && /\/accounts\/[^/]+\/test$/.test(new URL(r.url()).pathname), { timeout: 60_000 }));
        await form.getByTestId('connect-submit').click();
        const saved = await saving;
        const health = (await (await testing).json()).data?.health;
        const app = add.getByTestId('add-source-app');
        await app.waitFor({ timeout: 60_000 }).catch(() => undefined);
        const said = (await app.innerText({ timeout: 5_000 }).catch(() => '')).replace(/\s+/g, ' ');
        const seen = await fakes.asked();
        const refused = seen.refused.filter((r) => r.startsWith(siteHost));
        check(
          '1 Confluence, off for the team, is turned on inside Connect an app with the address, email and API token, the site takes the credential, and the dialog goes on to Set it up on the same base',
          allowed.every((s) => [200, 201, 409].includes(s)) && /Not turned on/.test(offRow) && saved.status() === 200 && health?.status === 'ok' && /connected/.test(said) && new URL(admin.url()).pathname === `/data/knowledge/${kbId}` && seen.asked.length > 0 && refused.length === 0,
          { allowed, offRow, saved: saved.status(), health, said, url: admin.url(), called: seen.asked.map((a) => a.path), refused },
        );
        await shootBothWidths(admin, 'knowledge', 'uc-1312-connected', async () => app.waitFor({ timeout: 60_000 }));
        const appNarrow = await fitsAt390(admin, app);
        check('1 at 390 wide the dialog says Confluence is connected inside the screen', appNarrow.ok, appNarrow.box);

        // Step 2: the spaces picker searched, the one space picked, and what Create and sync saves.
        await add.getByTestId('add-source-name').fill(`Loan policies ${TAG}`);
        const spaces = add.getByTestId('as-spaces-picker');
        const option = (name) => spaces.getByTestId('as-spaces-option').filter({ hasText: name });
        // Before a search the picker lists every space of the site; the search's answer leaves one.
        await option('Store operations').waitFor({ timeout: 60_000 });
        await spaces.locator('input').fill('loan');
        await option('Store operations').waitFor({ state: 'detached', timeout: 60_000 });
        await option('Loan policies').waitFor({ timeout: 60_000 });
        const offered = await spaces.getByTestId('as-spaces-option').allInnerTexts();
        await shootBothWidths(admin, 'knowledge', 'uc-1312-spaces-picker', async () => option('Loan policies').waitFor({ timeout: 60_000 }));
        const optionNarrow = await fitsAt390(admin, option('Loan policies'));
        const offeredNarrow = await spaces.getByTestId('as-spaces-option').allInnerTexts();
        await option('Loan policies').click();
        await spaces.getByText(/^1 picked/).waitFor({ timeout: 60_000 });
        await add.locator('#as-attachments').click();
        const creating = armed(admin.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/sources'), { timeout: 60_000 }));
        await add.getByTestId('add-source-create').click({ timeout: 60_000 });
        const created = await creating;
        const source = created ? (await created.json()).data : undefined;
        const picked = created?.request().postDataJSON()?.config?.values;
        const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
        const get = async (path) => (await (await fetch(`${kb}/v1/sources/${source.id}${path}`, { headers: H })).json()).data;
        const kept = source ? (await get(''))?.config?.values : undefined;
        check(
          '2 the spaces picker searched for "loan" offers Loan policies only, and the source is saved on that one space with its attachments',
          offered.length === 1 && offered[0].includes('Loan policies') && created?.status() === 201 && picked?.spaces?.length === 1 && JSON.stringify(kept?.spaces) === JSON.stringify(picked?.spaces) && kept?.attachments === true,
          { offered, status: created?.status(), sent: picked, kept },
        );
        check('2 at 390 wide the picker offers the one space inside the screen', optionNarrow.ok && offeredNarrow.length === 1 && offeredNarrow[0].includes('Loan policies'), { offered: offeredNarrow, box: optionNarrow.box });

        await admin.context().close();
        const page = await signedIn(browser, consoleUrl, JAMES, errors);

        // A run still queued or running has not read every item, so the list is read once the runs have ended.
        const runsEnded = async () => {
          for (let i = 0; i < 360; i++) {
            const runs = (await get('/runs'))?.data ?? [];
            if (runs.length && runs.every((r) => r.status !== 'running' && r.status !== 'queued')) return runs;
            await new Promise((r) => setTimeout(r, 500));
          }
          return [];
        };
        /** Asks the Playground and answers the chunks it showed for that question, as the screen words them. */
        const askPlayground = async (question) => {
          await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=playground`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await page.locator('#pg-question').fill(question, { timeout: 120_000 });
          await page.getByTestId('pg-ask').click();
          await openResult(page, 120_000);
          const chunks = page.getByTestId('pg-turn').last().getByTestId('pg-pieces');
          await chunks.waitFor({ timeout: 120_000 });
          return chunks;
        };

        // Step 3: the first sync indexes the space's pages and the attachment, and the Playground quotes the fee.
        const first = await runsEnded();
        await page.goto(`${consoleUrl}/data/sources/${source.id}?tab=items`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Fees 2026', { exact: true }).first().waitFor({ timeout: 120_000 });
        const listed = await page.locator('main').innerText();
        const rows = (await get('/items?pageSize=100'))?.data ?? [];
        const expected = ['Fees 2026', 'Fees 2025', 'Fee waivers', 'Travel to branch audits', 'Travel expenses', 'Fee schedule 2026.pdf'];
        const others = ['Holiday closures', 'Opening hours, King Street', 'Opening hours, Harbour Road'];
        check(
          '3 the first sync indexes the five pages and the attachment of the space, and the Items tab lists them and no page of the other space',
          first.length === 1 && first[0].status === 'success' && rows.length === expected.length && rows.every((r) => r.status === 'indexed') && expected.every((t) => listed.includes(t)) && !others.some((t) => listed.includes(t)),
          { runs: first.map((r) => [r.status, r.counts]), items: rows.map((r) => [r.title, r.status]), listed: listed.slice(0, 600) },
        );
        await page.setViewportSize({ width: 390, height: 844 });
        await page.getByText('Fees 2026', { exact: true }).first().waitFor({ timeout: 60_000 }).catch(() => undefined);
        const listedNarrow = await page.locator('main').innerText();
        await page.setViewportSize({ width: 1440, height: 900 });
        check('3 at 390 wide the Items tab lists the same five pages and the attachment', expected.every((t) => listedNarrow.includes(t)) && !others.some((t) => listedNarrow.includes(t)), listedNarrow.slice(0, 600));
        let chunks = await askPlayground('late fee');
        const before = await chunks.innerText();
        await shootBothWidths(page, 'knowledge', 'uc-1312-playground-25', async () => chunks.waitFor({ timeout: 60_000 }));
        const beforeNarrow = await fitsAt390(page, chunks.getByText(/25 dollars/).first());
        check('3b the Playground asked "late fee" quotes 25 dollars from Fees 2026', before.includes('Fees 2026') && before.includes('25 dollars') && !before.includes('30 dollars'), before.slice(0, 400));
        check('3b at 390 wide the 25 dollars quote fits the screen', beforeNarrow.ok, beforeNarrow.box);
        // A chunk in the Playground opens the document inside the console, which shows no address of its own; the
        // way out to Confluence is the document opened from the base's Documents tab.
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Fees 2026', { exact: true }).first().click({ timeout: 120_000 });
        const atSource = page.getByRole('link', { name: 'Open at source' }).first();
        await atSource.waitFor({ timeout: 60_000 }).catch(() => undefined);
        const link = await atSource.getAttribute('href', { timeout: 5_000 }).catch(() => null);
        check('3c the document opened from the Documents tab links to the page in Confluence', !!link && link.startsWith(`${site.siteUrl}/`) && link.endsWith('/pages/1101'), { link, site: site.siteUrl });
        const linkNarrow = await fitsAt390(page, atSource);
        check('3c at 390 wide the link to the page in Confluence fits the screen', linkNarrow.ok, linkNarrow.box);

        // Step 4: the page is edited in Confluence; Sync now in the base's sources, then the same question.
        const edited = await fakes.change('edit');
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=sources`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('button', { name: 'Open menu' }).first().click({ timeout: 120_000 });
        const syncing = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/sources/${source.id}/sync`), { timeout: 60_000 }));
        await page.getByRole('menuitem', { name: 'Sync now' }).click({ timeout: 60_000 });
        const asked = await syncing;
        const second = await runsEnded();
        chunks = await askPlayground('late fee');
        const after = await chunks.innerText();
        check(
          '4 after the page is edited and Sync now is pressed, the Playground quotes 30 dollars, not 25',
          /30 dollars/.test(edited.said ?? '') && [200, 202].includes(asked?.status()) && second.length === 2 && second.every((r) => r.status === 'success') && after.includes('30 dollars') && !after.includes('25 dollars'),
          { edited, asked: asked?.status(), runs: second.map((r) => [r.status, r.counts]), chunks: after.slice(0, 400) },
        );
        const afterNarrow = await fitsAt390(page, chunks.getByText(/30 dollars/).first());
        const afterNarrowText = await chunks.innerText();
        check('4 at 390 wide the 30 dollars quote fits the screen', afterNarrow.ok && !afterNarrowText.includes('25 dollars'), afterNarrow.box);
        check('no page errors', errors.length === 0, errors);
        await page.context().close();
      } catch (e) {
        // What the console showed when a step could not go on, so the failure says why.
        const shown = browser.contexts().at(-1)?.pages()[0];
        if (shown) {
          console.log(`the page when it stopped: ${(await shown.locator('body').innerText().catch(() => '')).slice(0, 1500)}`);
        }
        throw e;
      } finally {
        await browser.close();
      }
    },
    { platform: true, tools: { env: { ...fakes.info.settings } }, kbEnv: { OPS_TOOLS_URL: tools } },
  );
} finally {
  fakes.stop();
}

finish();
