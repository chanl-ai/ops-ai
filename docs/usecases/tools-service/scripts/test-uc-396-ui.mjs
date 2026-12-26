// uc-396 a builder adds an MCP server behind OAuth by its address and signs in once, ui layer:
// docs/usecases/tools-service/mcp-sign-in.md. The server is added by its address through the API, as the api layer adds
// it. Priya, an Operations admin, opens its app page, sets it to each person's own account in Settings, signs in with
// hers through the pop-up on My connections, which says whom it acts as; Test now then works with her account.
// The browser reaches the bank stand-in's sign-in host on its own address, as tools-service does by its name map.
import { asRole, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { CONNECTION_STACK, allowBank, tools } from '../../lib/connection_ui.mjs';
import { PASSWORD, PRIYA } from '../../lib/workflow_ui.mjs';

const RUN = Math.random().toString(36).slice(2, 6);
const send = async (method, path, headers, body) => {
  const r = await fetch(`${tools}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
};

await withUiStack(
  async (consoleUrl, stack) => {
    await allowBank(stack.bank);
    const P = await asRole('admin');
    const server = `https://${stack.bank.host}/mcp/screening`;
    const made = await send('POST', '/v1/apps', P, { serverUrl: server, name: `uc396 screening ${RUN}`, signIn: 'team', sandbox: false });
    if (made.status !== 201) throw new Error(`adding the MCP server: ${made.status}`);
    const app = made.data.appId;

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      await page.context().route(`https://${stack.bank.host}/**`, async (route) => {
        const u = new URL(route.request().url());
        const response = await route.fetch({ url: `${stack.bank.url}${u.pathname}${u.search}`, headers: { ...route.request().headers(), host: stack.bank.host }, maxRedirects: 0, ignoreHTTPSErrors: true });
        await route.fulfill({ response });
      });
      await page.goto(`${consoleUrl}/integrations/apps/${encodeURIComponent(app)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('app-tab-settings').click({ timeout: 90_000 });
      // Who signs in: the app page's two answers; Each person signs in is picked.
      const everyone = page.getByTestId('app-everyone').locator('label[for="who-each"]');
      await everyone.waitFor({ timeout: 30_000 });
      const changed = page.waitForResponse((r) => r.request().method() === 'PATCH' && /\/accounts\/[^/]+$/.test(r.url()), { timeout: 30_000 }).catch(() => undefined);
      await everyone.click();
      await changed;
      // Her own sign-in is on My connections; the app page's link sends her there (lib/app-state.ts, headerActionFor),
      // and the app's card there opens her page for it.
      const toMine = page.getByTestId('app-own-sign-in');
      const offered = await toMine.waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const card = page.getByTestId(`connector-open-${app}`);
      let arrived = false;
      if (offered) {
        await toMine.click();
        arrived = await card.waitFor({ timeout: 90_000 }).then(() => true, () => false);
      }
      check('7 Priya sets the MCP app to each person’s own account, and its page’s link takes her to My connections', offered && arrived, { offered, arrived, at: new URL(page.url()).pathname });
      await card.click();
      await page.waitForURL((u) => u.pathname === `/work/connections/${encodeURIComponent(app)}`, { timeout: 90_000 });
      const connect = page.getByTestId(`connector-action-${app}`);
      await connect.waitFor({ timeout: 60_000 });
      const [popup] = await Promise.all([page.waitForEvent('popup', { timeout: 30_000 }), connect.click()]);
      popup.on('pageerror', (e) => errors.push(`popup: ${e.message}`));
      const closed = await popup.waitForEvent('close', { timeout: 60_000 }).then(() => true, () => false);
      const actsAs = page.getByText(/^Acts as you · /);
      const state = await actsAs.waitFor({ timeout: 30_000 }).then(() => actsAs.innerText(), () => '');
      check('7 she signs in once through the pop-up, and the app says whom it acts as', closed && /^Acts as you · \S+@\S+ · since /.test(state), { closed, state });

      const answered = page.waitForResponse((r) => r.request().method() === 'POST' && /\/accounts\/[^/]+\/test$/.test(r.url()), { timeout: 60_000 });
      await page.getByTestId('connector-test').click();
      const res = await answered;
      const health = (await res.json()).data?.health ?? {};
      const toast = page.locator('[data-sonner-toast]', { hasText: `uc396 screening ${RUN} works` });
      const said = await toast.waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('8 Test now works with her own account, answered 200', said && health.status === 'ok' && health.httpStatus === 200 && res.request().postDataJSON()?.account === 'self', { said, health });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  CONNECTION_STACK,
);

finish();
