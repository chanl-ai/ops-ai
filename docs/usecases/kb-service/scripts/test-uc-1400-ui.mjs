// uc-1400 see how far a sync is, what failed and try it again, ui layer:
// docs/usecases/knowledge/sync-progress-and-failures.md. Steps 7 to 9: the Sync panel of a source's page as James, a
// builder, and as Ravi, a viewer, at 1440 and 390. The source and its failed file are made through the API as James.
import { FILES_PORT, KB_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const files = `http://127.0.0.1:${FILES_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const RAVI = 'r.menon@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
// A PDF header with nothing a reader can use after it: the upload is taken and the reading fails.
const BROKEN = Buffer.from('%PDF-1.7\n%%EOF\n');
const FEES = Buffer.from('# Wire fees\n\nAn outgoing wire costs 25 dollars.');

await withUiStack(
  async (consoleUrl) => {
    const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops' };
    const J = { ...H, 'Content-Type': 'application/json' };
    const upload = async (name, mime, body) => {
      const ticket = (await (await fetch(`${files}/v1/files/uploads`, { method: 'POST', headers: J, body: JSON.stringify({ name, size: body.length, mime, purpose: 'knowledge_source' }) })).json()).data;
      await fetch(new URL(ticket.uploadUrl, files), { method: 'PUT', headers: { ...H, ...ticket.headers }, body });
      return (await (await fetch(`${files}/v1/files/uploads/${ticket.fileId}/complete`, { method: 'POST', headers: H })).json()).data.file.id;
    };
    const fileIds = [await upload('fees.md', 'text/markdown', FEES), await upload('broken.pdf', 'application/pdf', BROKEN)];
    const source = (await (await fetch(`${kb}/v1/sources`, { method: 'POST', headers: J, body: JSON.stringify({ type: 'file', name: `Fee files ${TAG}`, fileIds }) })).json()).data;
    await fetch(`${kb}/v1/sources/${source.id}/sync`, { method: 'POST', headers: J, body: '{}' });

    const browser = await chromium.launch();
    const errors = [];
    const open = async (email, width) => {
      const page = await (await browser.newContext({ viewport: { width, height: 900 } })).newPage();
      page.setDefaultTimeout(60_000);
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'));
      await page.goto(`${consoleUrl}/data/sources/${source.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('sync-progress').waitFor({ timeout: 120_000 });
      return page;
    };
    try {
      // 7. The builder sees the failed file by name with its reason, and Try again.
      const james = await open(JAMES, 1440);
      const panel = james.getByTestId('sync-progress');
      await panel.getByTestId('sync-failed-list').waitFor();
      const listed = await panel.getByTestId('sync-failed-list').innerText();
      const offered = await panel.getByTestId('sync-try-again').count();
      check('7 the Sync panel names broken.pdf with a reason and offers Try again to the builder', /broken\.pdf/.test(listed) && listed.replace('broken.pdf', '').trim().length > 0 && /1 file could not be read/.test(await panel.innerText()) && offered === 1, { listed, offered });

      // 8. Try again: one retry is asked of the service, a new run takes the panel, and when that run has ended the
      // panel names the file again. The run the panel shows is read from its Open run link, so the wait cannot pass on
      // the list the first run left.
      const shown = async () => new URL((await panel.getByRole('link', { name: 'Open run' }).getAttribute('href')) ?? '', consoleUrl).searchParams.get('run');
      const before = await shown();
      const asked = james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/sources/${source.id}/sync`));
      await panel.getByTestId('sync-try-again').click();
      const sent = JSON.parse((await asked).request().postData() ?? '{}');
      await james.waitForFunction(
        (first) => {
          const el = document.querySelector('[data-testid="sync-progress"]');
          const run = new URL(el?.querySelector('a[href*="run="]')?.getAttribute('href') ?? '', location.origin).searchParams.get('run');
          return Boolean(run) && run !== first && el?.getAttribute('data-state') === 'failures' && Boolean(el.querySelector('[data-testid="sync-failed-list"]'));
        },
        before,
        { timeout: 120_000 },
      );
      const after = await shown();
      check('8 Try again asks the service for a retry, and the panel names the file again once the new run has ended', sent.retry === true && Boolean(before) && after !== before && /broken\.pdf/.test(await panel.getByTestId('sync-failed-list').innerText()), { sent, before, after });

      // 9. The viewer sees the same panel without Try again, at both widths.
      for (const width of [1440, 390]) {
        const ravi = await open(RAVI, width);
        const seen = ravi.getByTestId('sync-progress');
        await seen.getByTestId('sync-failed-list').waitFor();
        const text = await seen.innerText();
        const button = await seen.getByTestId('sync-try-again').count();
        const fits = await seen.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
        check(`9 at ${width} the viewer sees the failed file and no Try again, and the panel fits its width`, /broken\.pdf/.test(text) && button === 0 && fits, { text: text.slice(0, 200), button, fits });
      }
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
