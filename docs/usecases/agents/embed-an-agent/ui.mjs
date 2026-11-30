// uc-130 embed an agent, ui layer: docs/usecases/agents/embed-an-agent/page.md, console steps 6 to 9.
// The console on its own stack and database, signed in through platform-service. James builds in Operations and makes
// every embed through the Channels tab; Ravi is a viewer of Operations. Nothing here calls a service directly.
import { check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const AGENT = 'ag_fraud';
const TAG = Math.random().toString(36).slice(2, 6);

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

async function embed(page, name) {
  await page.getByTestId('widget-embed-open').click({ timeout: 120_000 });
  const dialog = page.getByRole('dialog', { name: 'Embed on a page' });
  await dialog.getByLabel('Name').fill(name);
  const origins = dialog.getByLabel('Pages allowed to embed it');
  await origins.fill(`https://intranet-${TAG}.bank.example`);
  await origins.press('Enter');
  await dialog.getByTestId('widget-embed-create').click();
  const shown = page.getByRole('dialog').filter({ has: page.getByTestId('widget-snippet') });
  const code = (await shown.getByTestId('widget-snippet').innerText({ timeout: 30_000 })).trim();
  const server = (await shown.getByTestId('widget-snippet-server').innerText()).trim();
  await page.keyboard.press('Escape');
  const id = /deployment: "([^"]+)"/.exec(code)?.[1];
  // The snippet is the mint-key flow: the page loads the loader with the deployment and tenant, and holds no key.
  const flow = !!id && code.includes('/embed/v1.js') && /tenant: "[^"<]+"/.test(code) && server.includes(`/v1/widget-deployments/${id}/sessions`) && server.includes('$OPS_WIDGET_KEY') && !/ok_[A-Za-z0-9]|wk\./.test(code);
  return { id, flow };
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const ravi = await signIn(browser, consoleUrl, 'r.menon@harborpine.example', errors);
      await ravi.goto(`${consoleUrl}/agents/${AGENT}?tab=channels`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await ravi.getByText('Embeds on other sites').waitFor({ timeout: 120_000 });
      const offered = (await ravi.getByTestId('widget-embed-open').count()) + (await ravi.getByTestId('widget-retire').count());
      check('6 a viewer sees the Channels tab and is offered no Embed on a page, Retire or Pause', offered === 0, { offered });

      const james = await signIn(browser, consoleUrl, 'j.richardson@harborpine.example', errors);
      await james.goto(`${consoleUrl}/agents/${AGENT}?tab=channels`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const [{ id: one, flow: oneFlow }, { id: two, flow: twoFlow }] = [await embed(james, `Intranet help ${TAG}`), await embed(james, `Branch kiosk ${TAG}`)];
      const row = (id) => james.locator(`[data-testid="widget-embed-row"][data-id="${id}"]`);
      await row(one).getByTestId('widget-keys-open').click({ timeout: 60_000 });
      const keys = james.getByRole('dialog', { name: /^Mint keys for/ });
      await keys.getByLabel('Name').fill(`Server ${TAG}`);
      await keys.getByTestId('widget-key-create').click();
      await keys.getByTestId('widget-key-expires').first().waitFor({ timeout: 30_000 });
      await james.keyboard.press('Escape');
      check('7 the builder embeds the agent twice and mints a key for the first', !!one && !!two && one !== two && oneFlow && twoFlow, { one, two, oneFlow, twoFlow });

      // A message sent in Preview is a real conversation through the embed, so the usage line counts it.
      await row(one).getByTestId('widget-preview-open').click({ timeout: 60_000 });
      let frame;
      for (let i = 0; i < 90 && !frame; i++) {
        frame = james.frames().find((f) => f.url().includes(`/embed/${one}`));
        if (!frame) await james.waitForTimeout(1_000);
      }
      const opened = james.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/widget\/[^/]+\/threads$/.test(r.url()), { timeout: 60_000 }).catch(() => undefined);
      await frame?.getByRole('textbox').first().fill('What is the daily wire limit for a personal account?');
      await frame?.getByRole('textbox').first().press('Enter');
      const started = (await opened)?.status();
      await james.goto(`${consoleUrl}/agents/${AGENT}?tab=channels`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // The row draws its counts before the conversation is counted; Last used appears once it has been.
      await row(one).getByText('Last used').waitFor({ timeout: 60_000 });
      const keysShown = (await row(one).getByTestId('widget-embed-keys').innerText({ timeout: 60_000 })).trim();
      const usage = (await row(one).getByTestId('widget-embed-usage').innerText()).trim();
      const quiet = (await row(two).getByTestId('widget-embed-usage').innerText()).trim();
      check('8 the first embed shows its site, 1 key and 1 conversation, the second none', started === 201 && keysShown === '1' && /^1 conversation/.test(usage) && !/^1 conversation/.test(quiet), { started, keysShown, usage, quiet });

      await row(one).getByTestId('widget-retire').click();
      const dialog = james.getByRole('dialog');
      const retired = james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/channels/${one}/retire`), { timeout: 60_000 }).catch(() => undefined);
      await dialog.getByRole('button', { name: 'Retire' }).click();
      const status = (await retired)?.status();
      const shown = await row(one).getByText('Retired', { exact: true }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const actions = await row(one).getByRole('button').count();
      check('9 retiring the first embed shows Retired with no actions left on it', status === 200 && shown && actions === 0, { status, shown, actions });
      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, embed: true },
);
finish();
