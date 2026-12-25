// uc-1313 bring in Zendesk and keep it current, ui layer:
// docs/usecases/knowledge/bring-in-zendesk-and-keep-it-current.md, steps 1 to 4. The Zendesk plugin runs in the
// stack's tools-service against the fake help centre (docs/usecases/lib/fake_sharepoint_confluence.py, run as a
// script, which holds the sample help centre), and kb-service reads it through it. The team's sign-in goes through
// the API as the api layer proved it; then James, a builder, uses Add source's picker, Sync now and the Playground in
// the console. The edit at the help centre is made through the fakes, as `make fake-apps APP=zendesk DO=edit` makes it.
import { spawn } from 'node:child_process';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { KB_PORT, PLATFORM_PORT, ROOT, TOOLS_PORT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const APP = 'plugin:opsai.zendesk';
const TAG = Math.random().toString(36).slice(2, 6);
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

/** The fakes, started from their script; resolves with what it printed, and a reader of the lines it prints next. */
async function startFakes() {
  const child = spawn('uv', ['run', '--quiet', '--directory', join(ROOT, 'services/agents-service'), 'python', join(ROOT, 'docs/usecases/lib/fake_sharepoint_confluence.py')], {
    stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PYTHONPATH: join(ROOT, 'docs/usecases/lib') },
  });
  const lines = [];
  const waiting = [];
  createInterface({ input: child.stdout }).on('line', (l) => (waiting.length ? waiting.shift()(l) : lines.push(l)));
  const next = () => new Promise((resolve, reject) => {
    if (lines.length) return resolve(lines.shift());
    waiting.push(resolve);
    child.once('exit', (code) => reject(new Error(`the fakes exited with ${code}`)));
  });
  const ask = async (line) => (child.stdin.write(`${JSON.stringify(line)}\n`), JSON.parse(await next()));
  return { child, info: JSON.parse(await next()), ask };
}

const fakes = await startFakes();
const plugins = { OPS_PLUGIN_PATHS: JSON.stringify(fakes.info.pluginPaths) };
const site = fakes.info.zendesk.siteUrl;

try {
  await withUiStack(
    async (consoleUrl) => {
      // The team's set-up: Security allows the hosts and range, Priya (team admin) signs the team in to Zendesk.
      const admin = { Authorization: `Bearer ${await tokenFor('p.shah@harborpine.example')}`, 'X-Team-Id': 'team_ops' };
      const security = { Authorization: `Bearer ${await tokenFor('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security' };
      const done = await fakes.ask({ tools: `http://127.0.0.1:${TOOLS_PORT}`, admin, security, apps: ['zendesk'] });

      const browser = await chromium.launch();
      const errors = [];
      try {
        const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
        const page = await context.newPage();
        page.on('pageerror', (e) => errors.push(e.message));
        await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByLabel('Email').fill(JAMES);
        await page.getByLabel('Password').fill('northfield-demo');
        await page.getByRole('button', { name: /^Sign in/ }).first().click();
        await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

        // Step 1: the app's page says Connected once the team is signed in on the help centre's own page.
        await page.goto(`${consoleUrl}/data/connectors/${encodeURIComponent(APP)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const badge = page.getByTestId('app-status').first();
        await badge.waitFor({ timeout: 120_000 });
        const state = await badge.getAttribute('data-state');
        const said = (await badge.innerText()).trim();
        check('1 after the team signs in on the help centre\'s own page, the Zendesk app page says Connected', done.zendesk?.done === 200 && state === 'connected' && said.includes('Connected'), { signed: done.zendesk, state, said });

        await page.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('button', { name: 'New knowledge base' }).first().click({ timeout: 120_000 });
        await page.getByLabel('Name').fill(`Loan policies ${TAG}`);
        const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
        await page.getByTestId('kb-create').click();
        const kbId = (await (await made).json()).data.id;
        await page.waitForURL(`**/knowledge/${kbId}**`, { timeout: 60_000 });

        // Step 2: the categories picker searched, the one category picked, and what Create and sync saves.
        await page.getByTestId('kb-add-source').click({ timeout: 60_000 });
        await page.getByTestId('kb-add-apps').click();
        const add = page.getByTestId('add-source-wizard');
        await add.getByTestId('add-source-kind-help_center').click({ timeout: 60_000 });
        await add.getByTestId('add-source-next').click();
        await add.getByTestId('add-source-name').fill(`Loan policies ${TAG}`);
        const categories = add.getByTestId('as-categories-picker');
        const option = (name) => categories.getByTestId('as-categories-option').filter({ hasText: name });
        // Before a search the picker lists every category of the help centre; the search's answer leaves one.
        await option('Store operations').waitFor({ timeout: 60_000 });
        await categories.locator('input').fill('loan');
        await option('Store operations').waitFor({ state: 'detached', timeout: 60_000 });
        await option('Loan policies').waitFor({ timeout: 60_000 });
        const offered = await categories.getByTestId('as-categories-option').allInnerTexts();
        await shootBothWidths(page, 'knowledge', 'uc-1313-categories-picker', async () => option('Loan policies').waitFor({ timeout: 60_000 }));
        await page.setViewportSize({ width: 1440, height: 900 });
        await option('Loan policies').click();
        await categories.getByText(/^1 picked/).waitFor({ timeout: 60_000 });
        await add.locator('#as-attachments').click();
        await add.getByTestId('add-source-next').click();
        const creating = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/sources'), { timeout: 60_000 }));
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
        const edited = await fakes.ask({ app: 'zendesk', do: 'edit' });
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
        await context.close();
      } catch (e) {
        // What the console showed when a step could not go on, so the failure says why.
        const shown = await browser.contexts()[0]?.pages()[0];
        if (shown) {
          console.log(`the page when it stopped: ${(await shown.locator('body').innerText().catch(() => '')).slice(0, 1500)}`);
        }
        throw e;
      } finally {
        await browser.close();
      }
    },
    { platform: true, tools: { env: { ...fakes.info.settings, ...plugins } }, kbEnv: { ...plugins, OPS_TOOLS_URL: `http://127.0.0.1:${TOOLS_PORT}` } },
  );
} finally {
  fakes.child.stdin.end();
  setTimeout(() => fakes.child.kill('SIGTERM'), 10_000).unref();
}

finish();
