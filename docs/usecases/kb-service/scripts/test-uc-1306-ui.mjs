// uc-1306 add data in four ways without leaving the page, ui layer: docs/usecases/knowledge/add-data-in-four-ways.md.
// Signed in through platform-service as James. Steps 1 to 6 and 12 walk the dialogs of Add data source; steps 7 to 11
// (apps, a website, the source page) are added with their screens.
import { KB_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const BASE = `Fees ${TAG}`;
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const text = (name, body) => ({ name, mimeType: 'text/markdown', buffer: Buffer.from(body) });
// A PDF header with nothing a reader can use after it: the upload is taken and the reading fails.
const broken = { name: 'broken.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.7\n%%EOF\n') };
const FEES = text('fees.md', '# Wire fees\n\nAn outgoing wire costs 25 dollars.');
const LIMITS = text('limits.md', '# Limits\n\nA teller drawer holds at most 5,000 dollars.');

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const post = async (path, body) => (await (await fetch(`${kb}${path}`, { method: 'POST', headers: H, body: JSON.stringify(body) })).json()).data;
      const get = async (path) => (await (await fetch(`${kb}${path}`, { headers: H })).json()).data;
      const base = await post('/v1/knowledge-bases', { name: BASE, owner: JAMES });
      // 25 small sources in the team, two of them attached to the base.
      const names = Array.from({ length: 25 }, (_, n) => `uc1306 ${TAG} source ${String(n + 1).padStart(2, '0')}`);
      for (const [n, name] of names.entries()) await post('/v1/sources', { type: 'push', name, kbIds: n < 2 ? [base.id] : [] });

      const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
      page.setDefaultTimeout(60_000);
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'));
      await page.goto(`${consoleUrl}/data/knowledge/${base.id}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const toastOf = async (title) => (await page.locator('[data-sonner-toast]').filter({ hasText: title }).first().innerText()).replace(/\s+/g, ' ');

      // 1. The menu has four items and nothing else.
      await page.getByTestId('kb-add-source').first().click({ timeout: 120_000 });
      const items = (await page.getByRole('menuitem').allInnerTexts()).map((t) => t.split('\n')[0].trim());
      check('1 Add data source offers Upload files, Write a page, Connect an app and Use an existing source, nothing else', JSON.stringify(items) === JSON.stringify(['Upload files', 'Write a page', 'Connect an app', 'Use an existing source']), items);

      // 2. Upload three files: the dialog is titled like the item and the message counts what became of them.
      await page.getByTestId('kb-add-files').click();
      const upload = page.getByRole('dialog', { name: 'Upload files' });
      const titled = await upload.waitFor().then(() => true, () => false);
      const applies = await upload.getByTestId('add-applies').innerText();
      await upload.getByTestId('add-documents-upload').locator('input[type=file]').first().setInputFiles([FEES, LIMITS, broken]);
      const added = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/knowledge-bases/${base.id}/documents`)));
      await upload.getByTestId('add-documents-submit').click({ timeout: 120_000 });
      await added;
      const said = await toastOf('Added 3 files');
      let rows = [];
      for (let n = 0; n < 60 && rows.filter((d) => ['indexed', 'failed'].includes(d.status)).length < 3; n += 1) {
        await page.waitForTimeout(2000);
        rows = (await get(`/v1/knowledge-bases/${base.id}/documents?pageSize=50`)).data;
      }
      const failed = rows.filter((d) => d.status === 'failed').map((d) => d.path);
      check('2 Upload files is titled like its item, says what applies with a link to Settings, and its message counts the three files', titled && /Change in Settings/.test(applies) && /Added 3 files/.test(said) && !/sync started/i.test(said), { applies, said });
      check('2 the Documents tab settles to two ready and broken.pdf failed', rows.filter((d) => d.status === 'indexed').length === 2 && failed.join() === 'broken.pdf', rows.map((d) => [d.path, d.status]));

      // 3. Write a page without a title: the error is under Title and the text is kept.
      await page.getByTestId('kb-add-source').first().click();
      await page.getByTestId('kb-add-text').click();
      const write = page.getByRole('dialog', { name: 'Write a page' });
      await write.getByTestId('page-text').fill('A teller drawer holds at most 5,000 dollars.');
      await write.getByTestId('page-submit').click();
      const under = await write.locator('#page-title').evaluate((el) => el.closest('[data-slot="form-field"], div')?.parentElement?.innerText ?? '');
      check('3 without a title the error is under Title and the text is kept', /Give the page a title\./.test(under) && (await write.getByTestId('page-text').inputValue()).startsWith('A teller drawer'), under.slice(0, 200));

      // 4. Closing with text asks to discard; with none it closes at once.
      await page.keyboard.press('Escape');
      const asked = await page.getByRole('alertdialog', { name: 'Discard this page?' }).waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await page.getByTestId('page-discard').click();
      await write.waitFor({ state: 'hidden' });
      await page.getByTestId('kb-add-source').first().click();
      await page.getByTestId('kb-add-text').click();
      await write.waitFor();
      await page.keyboard.press('Escape');
      const closed = await write.waitFor({ state: 'hidden', timeout: 10_000 }).then(() => true, () => false);
      check('4 closing asks to discard only after something was typed', asked && closed, { asked, closed });

      // 5. A page under a title the base has: warned before anything is saved, then replaced.
      await post(`/v1/knowledge-bases/${base.id}/pages`, { title: 'Cash drawer limits', text: 'A teller drawer holds at most 5,000 dollars.' });
      await page.getByTestId('kb-add-source').first().click();
      await page.getByTestId('kb-add-text').click();
      await write.getByTestId('page-title').fill('Cash drawer limits');
      await write.getByTestId('page-text').fill('A teller drawer holds at most 7,500 dollars.');
      let saved = 0;
      page.on('request', (r) => (saved += r.method() === 'POST' && r.url().endsWith(`/v1/knowledge-bases/${base.id}/pages`) ? 1 : 0));
      await write.getByTestId('page-submit').click();
      const warned = await write.getByTestId('page-title-taken').waitFor().then(() => true, () => false);
      const before = saved;
      await write.getByRole('button', { name: 'Replace page' }).click();
      const replaced = await toastOf('Cash drawer limits replaced');
      const same = (await get(`/v1/knowledge-bases/${base.id}/documents?pageSize=50&search=${encodeURIComponent('Cash drawer limits')}`)).data.filter((d) => d.title === 'Cash drawer limits');
      check('5 a title the base has is warned before anything is saved, and Replace leaves one document of that title', warned && before === 0 && /replaced/.test(replaced) && same.length === 1, { warned, before, replaced, same: same.length });

      // 6. Use an existing source: the 23 the base does not read, a count, and search finds the 25th.
      await page.getByTestId('kb-add-source').first().click();
      await page.getByTestId('kb-add-attach').click();
      const attach = page.getByRole('dialog', { name: 'Use an existing source' });
      await attach.getByLabel('Search sources').fill(`uc1306 ${TAG}`);
      await attach.getByText(names[2]).waitFor();
      const shown = await attach.getByRole('checkbox').count();
      const count = await attach.getByTestId('attach-count').innerText();
      await attach.getByLabel('Search sources').fill(names[24]);
      await attach.getByText('1 source found').waitFor();
      const found = await attach.getByRole('checkbox').count();
      check('6 the list leaves out the two attached sources, counts the 23 others, and search finds the 25th', shown === 23 && /23 sources found/.test(count) && found === 1, { shown, count, found });
      await page.keyboard.press('Escape');

      // 12. A new base with a file that cannot be read: the base opens and names it.
      await page.goto(`${consoleUrl}/data/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: 'New knowledge base' }).click({ timeout: 120_000 });
      const create = page.getByRole('dialog', { name: 'New knowledge base' });
      await create.locator('#kb-name').fill(`Fees new ${TAG}`);
      await create.getByTestId('kb-create-files').locator('input[type=file]').first().setInputFiles([broken, FEES]);
      const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases')));
      await create.getByTestId('kb-create').click({ timeout: 120_000 });
      const second = (await (await made).json()).data.id;
      const opened = await page.waitForURL(`**/knowledge/${second}**`).then(() => true, () => false);
      check('12 the new base opens although one of its files cannot be read', opened, page.url());

      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
