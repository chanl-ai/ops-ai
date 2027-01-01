// uc-1402 try a source's settings on one document before saving, ui layer: docs/usecases/kb-service/try-source-settings-on-
// one-document.md, steps 7 to 11. James, a builder, changes a source's cleaning and split, previews them on its document,
// saves them, and then reads what cleaning removed on the document's page.
import { KB_PORT, PLATFORM_PORT, check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';

const kb = `http://127.0.0.1:${KB_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const MENU = 'Claims menu';
const RULES = [1, 2, 3, 4, 5, 6].map((n) => `<h2>Claim type ${n}</h2><p>A claim of type ${n} is settled within ${n + 2} working days of the last receipt.</p>`).join('');
const PAGE = `<html><head><title>Claims</title></head><body><nav><a href='/c'>${MENU}</a></nav><main>${RULES}</main></body></html>`;
const armed = (p) => (p.catch(() => undefined), p);

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const signedIn = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: JAMES, password: PASSWORD }) });
      const headers = { Authorization: `Bearer ${(await signedIn.json()).data.token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const send = async (method, path, body) => (await (await fetch(`${kb}${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined })).json()).data;
      const source = await send('POST', '/v1/sources', { type: 'push', name: `Claims ${TAG}`, cleaning: { furniture: false, mainContent: false }, ingest: { strategies: ['structure'] } });
      const item = (await send('POST', `/v1/sources/${source.id}/items`, { name: 'claims.html', title: 'Claims', mime: 'text/html', text: PAGE })).item;
      const stored = async () => (await send('GET', `/v1/items/${item.id}/chunks?pageSize=100`)).data.length;
      const before = await stored();

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const open = async () => {
        await page.goto(`${consoleUrl}/data/sources/${source.id}?tab=settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.locator('#set-furniture').waitFor({ timeout: 120_000 });
      };
      const preview = page.getByTestId('preview-source-settings');
      const sheet = page.getByTestId('settings-preview');
      const changeBoth = async () => {
        await page.locator('#set-furniture').click();
        await page.locator('#set-split').click();
        await page.getByRole('option', { name: 'Fixed size' }).click();
      };

      await open();
      const offered = await preview.count();
      await changeBoth();
      const marks = await page.getByText('Changed', { exact: true }).count();
      check('7 Preview is offered once a cleaning or split setting differs, and each one is marked Changed', offered === 0 && marks === 2 && (await preview.isVisible()), { offered, marks });

      const answered = armed(page.waitForResponse((r) => r.url().endsWith(`/v1/sources/${source.id}/preview-split`), { timeout: 60_000 }));
      await preview.click();
      const seen = (await (await answered).json()).data;
      const said = await page.getByTestId('settings-preview-counts').innerText({ timeout: 30_000 });
      const drawn = async (side) => sheet.getByTestId(`settings-preview-${side}`).getByRole('listitem').count();
      const lists = { now: await drawn('now'), then: await drawn('then') };
      const marked = await sheet.getByTestId('settings-preview-then').getByText(/^(New|Shorter|Changed)$/).count();
      check(
        '8 the preview opens on the source’s document, says how the chunks differ, and shows both lists with the changed ones marked',
        seen.now.count === before && lists.now === seen.now.count && lists.then === seen.then.count && said.includes(`${seen.then.count} chunk`) && said.includes(`instead of ${seen.now.count}`) && marked === seen.then.chunks.filter((c) => c.change).length && marked > 0,
        { said, lists, marked, before },
      );

      await sheet.getByRole('tab', { name: 'Text' }).click();
      const gone = sheet.getByTestId('removed-text');
      const struck = await gone.allInnerTexts();
      const kept = await send('GET', `/v1/sources/${source.id}`);
      check(
        '9 the Text tab strikes out the menu with why it goes, new with these settings, and nothing was saved',
        struck.length === 1 && struck[0].includes(MENU) && struck[0].includes('Page furniture · new') && kept.cleaning.furniture === false && (await stored()) === before,
        { struck, cleaning: kept.cleaning },
      );

      await shootBothWidths(page, 'knowledge', 'uc-1402-settings-preview', async () => {
        await open();
        await changeBoth();
        await preview.click();
        await page.getByTestId('settings-preview-counts').waitFor({ timeout: 60_000 });
        // The sheet slides in; the picture is of it at rest.
        await page.waitForTimeout(600);
      });
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      check('the preview fits a phone without scrolling sideways', wide <= 0, wide);
      await page.setViewportSize({ width: 1440, height: 1000 });

      // Table rows make no difference to a page with no table.
      await open();
      await page.locator('#set-table-rows').click();
      await preview.click();
      const same = await page.getByTestId('settings-preview-same').waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check('10 a change that makes no difference to the document says it stays the same', same);
      await page.keyboard.press('Escape');

      await open();
      await changeBoth();
      const saved = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().endsWith(`/v1/sources/${source.id}`), { timeout: 60_000 }));
      await page.getByTestId('save-source-settings').click();
      let run = (await (await saved).json()).data.rebuild;
      for (let i = 0; i < 60 && ['queued', 'running'].includes(run.status); i++) {
        await new Promise((r) => setTimeout(r, 1000));
        run = await send('GET', `/v1/sync-runs/${run.id}`);
      }
      await page.goto(`${consoleUrl}/data/knowledge/documents/${item.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const toggle = page.getByTestId('show-removed-text');
      await toggle.waitFor({ timeout: 120_000 });
      const hidden = await page.getByTestId('removed-text').count();
      await toggle.click();
      await page.getByTestId('removed-text').first().waitFor({ timeout: 30_000 });
      const shown = await page.getByTestId('removed-text').allInnerTexts();
      check('11 saved, the document’s page leaves the menu out and shows it struck out when asked', (await stored()) === seen.then.count && hidden === 0 && shown.length === 1 && shown[0].includes(MENU) && shown[0].includes('Page furniture') && !shown[0].includes('new'), { hidden, shown, run: run.status });
      await shootBothWidths(page, 'knowledge', 'uc-1402-removed-text', async () => {
        await page.getByTestId('removed-text').first().scrollIntoViewIfNeeded();
      });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
