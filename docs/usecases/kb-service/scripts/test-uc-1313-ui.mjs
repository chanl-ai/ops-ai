// uc-1313 bring in Zendesk and keep it current, ui layer:
// docs/usecases/knowledge/bring-in-zendesk-and-keep-it-current.md, steps 1 to 4. The fake apps run as a dev stack runs
// them, and the built-in Zendesk plugin runs in the stack's tools-service against the fake help centre. Security's
// addresses and the team's Zendesk client are set through the API, as the api layer proved them. Zendesk starts off
// for the team: Priya, the team admin, turns it on inside Add data source > Connect an app, signs the team in on the
// help centre's own page in a second window, and goes on to pick a category and create the source without leaving the
// base. James, a builder, then reads the items, asks the Playground and syncs. The edit at the help centre is made
// through the fakes' control route, as `make fake-apps APP=zendesk DO=edit` makes it.
import { KB_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

import { openSignIn } from '../../lib/connection_ui.mjs';
import { allowFakes, reachFakes, startFakes } from '../../lib/stack_fakes.mjs';
import { openResult } from '../../lib/test_panel.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const PRIYA = 'p.shah@harborpine.example';
const JAMES = 'j.richardson@harborpine.example';
const PLUGIN = 'opsai.zendesk';
const APP_NAME = 'Zendesk';
const TAG = Math.random().toString(36).slice(2, 6);
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

const fakes = await startFakes('zendesk');
const site = fakes.info.zendesk.siteUrl;

/** A person signed in on the console's own sign-in page, in a context of their own. */
async function signedIn(browser, consoleUrl, email, errors) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: true });
  const page = await context.newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

try {
  await withUiStack(
    async (consoleUrl) => {
      // Security allows the fakes' names and range, and the admin adds the team's Zendesk client; Zendesk stays off.
      const allowed = await allowFakes(fakes.info, { Authorization: `Bearer ${await tokenFor('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security' });
      const { clientId, clientSecret, siteUrl } = fakes.info.zendesk;
      const client = await fetch(`${tools}/v1/app-credentials`, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${await tokenFor(PRIYA)}`, 'X-Team-Id': 'team_ops' }, body: JSON.stringify({ app: `plugin:${PLUGIN}`, name: 'Acme Zendesk client', clientId, clientSecret, settings: { site_url: siteUrl } }) });

      const browser = await chromium.launch(reachFakes(fakes.info));
      const errors = [];
      try {
        // Step 1: from a base, Connect an app shows Zendesk off; the admin turns it on for everyone on the team's login
        // and signs in on the help centre's own page. Done goes on to Set it up in the same dialog.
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
        const win = admin.getByTestId('connect-window');
        await win.waitFor({ timeout: 30_000 });
        const asksWhose = await win.getByTestId('connect-window-whose').count();
        const offers = await win.getByText(/login everyone in the team uses/).count();
        const popup = await openSignIn(admin);
        await popup.waitForEvent('close', { timeout: 60_000 }).catch(() => undefined);
        await win.getByTestId('connect-window-connect-mine').waitFor({ state: 'detached', timeout: 60_000 }).catch(() => undefined);
        await win.getByTestId('connect-window-done').click();
        const app = add.getByTestId('add-source-app');
        await app.waitFor({ timeout: 60_000 }).catch(() => undefined);
        const said = (await app.innerText({ timeout: 5_000 }).catch(() => '')).replace(/\s+/g, ' ');
        check(
          '1 Zendesk, off for the team, is turned on, asks nobody for a login of their own, and is signed in on the help centre\'s own page inside Connect an app, and the dialog goes on to Set it up on the same base',
          allowed.every((s) => [200, 201, 409].includes(s)) && client.status === 201 && /Not turned on/.test(offRow) && asksWhose === 0 && offers === 1 && /connected/.test(said) && new URL(admin.url()).pathname === `/data/knowledge/${kbId}`,
          { allowed, client: client.status, offRow, asksWhose, offers, said, url: admin.url() },
        );
        await shootBothWidths(admin, 'knowledge', 'uc-1313-connected', async () => app.waitFor({ timeout: 60_000 }));
        await admin.setViewportSize({ width: 1440, height: 900 });

        // Step 2: the categories picker searched, the one category picked, and what Create and sync saves.
        await add.getByTestId('add-source-name').fill(`Loan policies ${TAG}`);
        const categories = add.getByTestId('as-categories-picker');
        const option = (name) => categories.getByTestId('as-categories-option').filter({ hasText: name });
        // Before a search the picker lists every category of the help centre; the search's answer leaves one.
        await option('Store operations').waitFor({ timeout: 60_000 });
        await categories.locator('input').fill('loan');
        await option('Store operations').waitFor({ state: 'detached', timeout: 60_000 });
        await option('Loan policies').waitFor({ timeout: 60_000 });
        const offered = await categories.getByTestId('as-categories-option').allInnerTexts();
        await shootBothWidths(admin, 'knowledge', 'uc-1313-categories-picker', async () => option('Loan policies').waitFor({ timeout: 60_000 }));
        await admin.setViewportSize({ width: 1440, height: 900 });
        await option('Loan policies').click();
        await categories.getByText(/^1 picked/).waitFor({ timeout: 60_000 });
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
          '2 the categories picker searched for "loan" offers Loan policies only, and the source is saved on that one category',
          offered.length === 1 && offered[0].includes('Loan policies') && created?.status() === 201 && picked?.categories?.length === 1 && JSON.stringify(kept?.categories) === JSON.stringify(picked?.categories) && kept?.attachments === true,
          { offered, status: created?.status(), sent: picked, kept },
        );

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
        /** Asks the Playground and answers the passages it showed for that question, as the screen words them. */
        const askPlayground = async (question) => {
          await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=playground`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await page.locator('#pg-question').fill(question, { timeout: 120_000 });
          await page.getByTestId('pg-ask').click();
          await openResult(page, 120_000);
          const pieces = page.getByTestId('pg-turn').last().getByTestId('pg-pieces');
          await pieces.waitFor({ timeout: 120_000 });
          return pieces;
        };

        // Step 3: the first sync indexes the category's articles and the attachment, and the Playground quotes the fee.
        const first = await runsEnded();
        await page.goto(`${consoleUrl}/data/sources/${source.id}?tab=items`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Fees 2026', { exact: true }).first().waitFor({ timeout: 120_000 });
        const listed = await page.locator('main').innerText();
        const rows = (await get('/items?pageSize=100'))?.data ?? [];
        const expected = ['Fees 2026', 'Fees 2025', 'Travel to branch audits', 'Travel expenses', 'Fee schedule 2026.pdf'];
        check(
          '3 the first sync indexes the four articles and the attachment of the category, and the Items tab lists them and no article of the other category',
          first.length === 1 && first[0].status === 'success' && rows.length === expected.length && rows.every((r) => r.status === 'indexed') && expected.every((t) => listed.includes(t)) && !listed.includes('Holiday closures') && !listed.includes('Fee waivers'),
          { runs: first.map((r) => [r.status, r.counts]), items: rows.map((r) => [r.title, r.status]), listed: listed.slice(0, 600) },
        );
        let pieces = await askPlayground('late fee');
        const before = await pieces.innerText();
        await shootBothWidths(page, 'knowledge', 'uc-1313-playground-25', async () => pieces.waitFor({ timeout: 60_000 }));
        await page.setViewportSize({ width: 1440, height: 900 });
        check('3b the Playground asked "late fee" quotes 25 dollars from Fees 2026', before.includes('Fees 2026') && before.includes('25 dollars') && !before.includes('30 dollars'), before.slice(0, 400));
        // A passage in the Playground opens the document inside the console, which shows no address of its own; the
        // way out to the help centre is the document opened from the base's Documents tab.
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Fees 2026', { exact: true }).first().click({ timeout: 120_000 });
        const atSource = page.getByRole('link', { name: 'Open at source' }).first();
        await atSource.waitFor({ timeout: 60_000 }).catch(() => undefined);
        const link = await atSource.getAttribute('href', { timeout: 5_000 }).catch(() => null);
        check('3c the document opened from the Documents tab links to the article at the help centre', !!link && link.startsWith(`${site}/hc/`) && link.endsWith('/articles/1101'), { link, site });

        // Step 4: the article is edited at the help centre; Sync now in the base's sources, then the same question.
        const edited = await fakes.change('edit');
        await page.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=sources`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('button', { name: 'Open menu' }).first().click({ timeout: 120_000 });
        const syncing = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/sources/${source.id}/sync`), { timeout: 60_000 }));
        await page.getByRole('menuitem', { name: 'Sync now' }).click({ timeout: 60_000 });
        const asked = await syncing;
        const second = await runsEnded();
        pieces = await askPlayground('late fee');
        const after = await pieces.innerText();
        await page.setViewportSize({ width: 390, height: 844 });
        const quote = pieces.getByText(/30 dollars/).first();
        await quote.waitFor({ timeout: 60_000 }).catch(() => undefined);
        const box = await quote.boundingBox().catch(() => null);
        await page.setViewportSize({ width: 1440, height: 900 });
        check(
          '4 after the article is edited and Sync now is pressed, the Playground quotes 30 dollars, not 25, and the quote fits at 390 wide',
          /30 dollars/.test(edited.said ?? '') && [200, 202].includes(asked?.status()) && second.length === 2 && second.every((r) => r.status === 'success') && after.includes('30 dollars') && !after.includes('25 dollars') && !!box && box.x >= 0 && box.x + box.width <= 390,
          { edited, asked: asked?.status(), runs: second.map((r) => [r.status, r.counts]), pieces: after.slice(0, 400), box },
        );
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
