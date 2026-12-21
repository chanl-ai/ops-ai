// uc-107 a team manages its own secrets in one place, ui layer: docs/usecases/console/secrets-in-one-place.md.
// Signed in through platform-service as the seeded people. An Operations module whose operations read one secret from
// the fake core bank's query-key route is set up through the API; Operations' secret starts with a wrong value, so a
// live run fails until the rotation. Each step is checked on its own.
import { PLATFORM_PORT, TOOLS_PORT, approveToolReview, check, chromium, finish, required, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PEOPLE, allowBank, authHeaders, setWriteApprovals, setup, signInAs } from '@ops-ai/usecase-runner/steps';

const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const TAG = Math.random().toString(36).slice(2, 6);
const KEY = `STMT_KEY_${TAG.toUpperCase()}`;
const OPS = [`get_statement_${TAG}`, `get_statement_copy_${TAG}`];
// Three more read the same key, so the Used by cell has five and must cap its chips at three.
const MORE = [`get_statement_a_${TAG}`, `get_statement_b_${TAG}`, `get_statement_c_${TAG}`];
const ACCOUNT = 'CHQ-2219';
// The fake bank's key (FAKE_BANK_KEY's default); the secret holds a wrong one until Sam rotates it.
const BANK_KEY = 'dev-bank-key';
const JAMES = 'j.richardson@harborpine.example';
const SAM = 's.adeyemi@harborpine.example';
const as = (email, team = 'team_ops') => authHeaders(email, { team });
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 300));
    return undefined;
  }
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
  async (consoleUrl, stack) => {
    const S = await as(SAM, 'team_security');
    const J = await as(JAMES, 'team_ops');
    const N = await as('n.petrov@harborpine.example', 'team_security');
    await allowBank(await signInAs(SAM, { team: 'team_security' }), stack.bank, 'uc-107');
    // Operations' own secret: James, a builder there, adds it in the team his module belongs to.
    await setup(await fetch(`${tools}/v1/secrets`, { method: 'POST', headers: J, body: JSON.stringify({ name: KEY, value: 'not-the-key' }) }));
    const id = (await setup(await fetch(`${tools}/v1/tool-modules/blank`, { method: 'POST', headers: J, body: JSON.stringify({ displayName: `Statements ${TAG}`, name: `uc107-stmt-${TAG}`, type: 'http' }) }))).id;
    for (const name of [...OPS, ...MORE]) {
      await setup(await fetch(`${tools}/v1/tool-modules/${id}/operations`, { method: 'POST', headers: J, body: JSON.stringify({ name, description: 'The latest statement', access: 'read', method: 'GET', url: `https://${stack.bank.host}/accounts/{account_id}/statement?api_key={{${KEY}}}`, headers: [] }) }));
    }
    await setup(await fetch(`${tools}/v1/tool-modules/${id}/reviews`, { method: 'POST', headers: J, body: JSON.stringify({ note: 'uc-107' }) }));
    await approveToolReview(id, N, J);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const sam = await signIn(browser, consoleUrl, SAM, errors);
      const james = await signIn(browser, consoleUrl, JAMES, errors);
      // Settings > Secrets as `who`, searched for the key; the row, which is absent when `who`'s team holds no such key.
      const search = async (who, name = KEY) => {
        await who.goto(`${consoleUrl}/settings/secrets`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        // The search is the server's; its answer re-renders the rows, which would close a row menu opened before it.
        const searched = armed(who.waitForResponse((r) => r.url().includes(`/v1/secrets?`) && r.url().includes(`search=${name}`), { timeout: 60_000 }));
        await who.getByPlaceholder('Search secrets…').fill(name);
        await searched;
        return who.getByRole('row', { name: new RegExp(name) });
      };
      const secretsPage = async () => {
        const row = await search(james);
        await row.waitFor({ timeout: 120_000 });
        return row;
      };
      const menu = async (row, item) => {
        await row.getByRole('button', { name: 'Open menu' }).click();
        return james.getByRole('menuitem', { name: item });
      };
      // A live run of one operation from its workbench, as James; the gateway's answer.
      const runLive = async (op) => {
        await james.goto(`${consoleUrl}/tools/${id}/operations/${op}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const panel = james.getByTestId('module-test-panel');
        await panel.waitFor({ timeout: 120_000 });
        await panel.getByRole('radio', { name: 'Real' }).or(panel.getByRole('button', { name: 'Real' })).first().click();
        await panel.locator('#t-account_id').fill(ACCOUNT);
        const ran = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${id}/test`), { timeout: 60_000 }));
        await panel.getByRole('button', { name: 'Run' }).click();
        const res = await ran;
        const text = res ? await res.text() : '';
        const data = required({ status: res?.status() ?? 0, data: text ? JSON.parse(text).data : undefined, text }, `live run of ${op}`);
        return { status: data.status, code: data.output?.error?.code, leaked: text.includes(BANK_KEY) };
      };

      // 1. The secret lists both operations that read it, each linked to its workbench.
      await step('1 the secret lists the operations that read it', async () => {
        const row = await secretsPage();
        const users = james.getByTestId(`secret-users-${KEY}`);
        const links = await users.getByRole('link').evaluateAll((as) => as.map((a) => a.getAttribute('href')));
        // Five operations read it: three chips, each linked to its workbench, then "and 2 more" naming the rest.
        const more = users.getByTestId(`secret-users-more-${KEY}`);
        const rest = await more.hover().then(() => james.getByRole('tooltip').first().innerText(), () => '');
        const all = [...OPS, ...MORE];
        check(
          '1 the secret lists three operations and counts the rest',
          links.length === 3 && links.every((h) => all.some((op) => h === `/data/tools/${id}/operations/${op}`)) && (await more.innerText()) === 'and 2 more' && all.filter((op) => !links.some((h) => h.endsWith(`/${op}`))).every((op) => rest.includes(op)) && (await row.count()) === 1,
          { links, rest },
        );
      });

      // 1b. Storage credentials, the Security admin's to see, draw skeleton rows while they load, not a line of text.
      await step('1b storage credentials load as skeleton rows', async () => {
        await sam.route('**/settings/storage/credentials', async (route) => {
          await new Promise((r) => setTimeout(r, 4000));
          await route.fallback();
        });
        await sam.goto(`${consoleUrl}/settings/workspace/storage`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const skeleton = await sam.getByTestId('storage-credentials-loading').waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const text = await sam.getByText('Loading…', { exact: true }).count();
        await sam.unroute('**/settings/storage/credentials');
        check('1b storage credentials load as skeleton rows', skeleton && text === 0, { skeleton, text });
      });

      // 2. Delete stays off while the operations read it, with them as the reason.
      await step('2 delete is off while operations read it', async () => {
        const row = await secretsPage();
        const del = await menu(row, /Delete/);
        const disabled = (await del.getAttribute('aria-disabled')) === 'true' || (await del.getAttribute('data-disabled')) !== null;
        const reason = await del.innerText();
        await james.keyboard.press('Escape');
        const api = await fetch(`${tools}/v1/secrets/${KEY}`, { method: 'DELETE', headers: J });
        check('2 delete is off while operations read it, naming them', disabled && reason.includes('Read by') && reason.includes(OPS[0]) && api.status === 409, { disabled, reason, api: api.status });
      });

      // 2b. Rename is off for the same reason: the operations name it, so a new name would break them.
      await step('2b rename is off while operations read it, naming them', async () => {
        const row = await secretsPage();
        const item = await menu(row, /Rename/);
        const disabled = (await item.getAttribute('aria-disabled')) === 'true' || (await item.getAttribute('data-disabled')) !== null;
        const reason = await item.innerText();
        await james.keyboard.press('Escape');
        const api = await fetch(`${tools}/v1/secrets/${KEY}/rename`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: `${KEY}_NEW` }) });
        check('2b rename is off while operations read it, naming them', disabled && reason.includes(OPS[0]) && api.status === 409, { disabled, reason, api: api.status });
      });

      // 2c. A secret no operation reads is renamed from its row; its last four characters stay with it.
      await step('2c a secret no operation reads is renamed from its row, its value kept', async () => {
        const spare = `SPARE_${TAG.toUpperCase()}`;
        const made = await fetch(`${tools}/v1/secrets`, { method: 'POST', headers: { ...J, 'Content-Type': 'application/json' }, body: JSON.stringify({ name: spare, value: 'spare-value-9z7q' }) });
        const row = await search(james, spare);
        await row.waitFor({ timeout: 60_000 });
        const ends = (await row.innerText()).includes('ending 9z7q');
        await (await menu(row, /Rename/)).click();
        const dialog = james.getByTestId('secret-rename');
        await dialog.locator('#secret-rename-name').fill(`${spare}_OLD`);
        const renamed = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/secrets/${spare}/rename`), { timeout: 60_000 }));
        await james.getByTestId('secret-rename-save').click();
        const res = await renamed;
        const moved = await (await search(james, `${spare}_OLD`)).filter({ hasText: 'ending 9z7q' }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
        check('2c a secret no operation reads is renamed from its row, its value kept', made.status === 201 && ends && res?.status() === 200 && moved, { made: made.status, ends, rename: res?.status(), moved });
      });

      // 3. With the wrong value both runs fail; after James rotates it in the console, both send the new value.
      await step('3 a rotation reaches both operations', async () => {
        const before = await runLive(OPS[0]);
        const row = await secretsPage();
        await (await menu(row, /Rotate/)).click();
        const dialog = james.getByRole('dialog', { name: `Rotate ${KEY}` });
        await dialog.locator('#secret-value').fill(BANK_KEY);
        const rotated = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/secrets/${KEY}/rotate`), { timeout: 60_000 }));
        await dialog.getByTestId('secret-submit').click();
        const res = await rotated;
        const after = [await runLive(OPS[0]), await runLive(OPS[1])];
        check(
          '3 a rotation reaches both operations',
          before.status === 401 && res?.status() === 200 && after.every((a) => a.status === 200 && !a.leaked),
          { before, rotate: res?.status(), after },
        );
      });

      // 4. Security's secret of the same name is Security's own: Operations' row and runs are untouched, and a secret is
      // never shared across teams from the page.
      await step('4 another team keeps its own secret under the same name', async () => {
        // The search's answer arrives before its rows render, so each count waits for what the page draws: the
        // filtered empty state, or the row.
        const own = () => fetch(`${tools}/v1/secrets?search=${KEY}&teamId=team_security`, { headers: S }).then((r) => r.json()).then((b) => (b.data?.data ?? []).filter((s) => s.name === KEY).length, () => -1);
        // Security holds none through the API too, so a stale empty state cannot pass for absent.
        const none = await own();
        const before = await search(sam);
        const absent = none === 0 && (await sam.getByText(/^No secrets (match these filters|yet)$/).waitFor({ timeout: 30_000 }).then(() => before.count(), () => -1)) === 0;
        await sam.getByRole('button', { name: /Add secret/ }).first().click();
        const dialog = sam.getByRole('dialog', { name: 'Add a secret' });
        const named = await dialog.getByText(/Saved in Security/).waitFor({ timeout: 15_000 }).then(() => true, () => false);
        const picker = await dialog.getByRole('group', { name: 'Teams' }).count();
        await dialog.locator('#secret-name').fill(KEY);
        await dialog.locator('#secret-value').fill('security-own-value');
        const made = armed(sam.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/secrets'), { timeout: 60_000 }));
        await dialog.getByTestId('secret-submit').click();
        const res = await made;
        // Security's own list through the API too, so a row the page never draws is told apart from a slow render.
        const listed = await own();
        const after = await search(sam);
        const theirs = await after.first().waitFor({ timeout: 30_000 }).then(() => after.count(), () => 0);
        const run = await runLive(OPS[0]);
        const row = await secretsPage();
        await row.getByRole('button', { name: 'Open menu' }).click();
        const items = await james.getByRole('menuitem').allInnerTexts();
        await james.keyboard.press('Escape');
        const version = (await row.innerText()).includes('v2');
        check(
          '4 another team keeps its own secret under the same name',
          absent && named && picker === 0 && res?.status() === 201 && listed === 1 && theirs === 1 && run.status === 200 && !run.leaked && version && !items.some((t) => /teams/i.test(t)),
          { none, absent, named, picker, made: res?.status(), listed, theirs, run, version, items },
        );
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: { bank: 'core' } },
);

finish();
