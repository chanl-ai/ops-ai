// What the connection ui scripts share: a custom app with its live account and, where asked, a sandbox account, set up
// through tools-service as its api layer sets one (docs/usecases/lib/connection_calls.py), and Test pressed on the
// app page's Keys row. Keys are entered through the API, as the api layer sets them.
import { TOOLS_PORT } from '@ops-ai/usecase-runner/harness';

import { as } from './workflow_ui.mjs';

export const tools = `http://127.0.0.1:${TOOLS_PORT}`;
/** Platform sign-in and tools-service with the core bank stand-in on https. */
export const CONNECTION_STACK = { platform: true, tools: { bank: 'core' } };

async function send(method, path, headers, body) {
  const r = await fetch(`${tools}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
}

/** Security lists the bank stand-in's host and range, so a test may reach it. */
export async function allowBank(bank) {
  const sam = await as('s.adeyemi@harborpine.example', 'team_security');
  await send('POST', '/v1/egress/hosts', sam, { value: bank.host, note: 'connection use case' });
  // The core bank's certificate-only listener is a second host on the same address.
  if (bank.mtlsHost) await send('POST', '/v1/egress/hosts', sam, { value: bank.mtlsHost, note: 'connection use case' });
  await send('POST', '/v1/egress/ranges', sam, { value: bank.range, note: 'connection use case' });
}

/** Sign-in kinds whose team account is a stored secret, connected only by a passing test. */
const KEY_KINDS = new Set(['api_key', 'basic', 'bearer', 'oauth2_client_credentials']);

/** An account's address under its app. */
export const accountPath = (account) => `/v1/apps/${encodeURIComponent(account.appId)}/accounts/${encodeURIComponent(account.id)}`;

async function keys(headers, account, body, { baseUrl, testPath }, what) {
  const settings = { baseUrl, testPath, ...(body.settings ?? {}) };
  const put = await send('PATCH', accountPath(account), headers, { revision: account.revision, ...body, settings });
  if (put.status !== 200) throw new Error(`setting ${what}: ${put.status}`);
  return put.data ?? account;
}

/**
 * A custom app of `kind` and its accounts, each `{ settings, secretValues }` set as `headers`' person, bound to
 * `baseUrl` and tested at `testPath`: `live` is the app's first account, `sandbox` a sandbox account beside it (the one
 * test runs use). With only a sandbox, the app's first account is that sandbox. Answers the first account, with the
 * sandbox under `sandboxAccount` when both were made. Throws on a refused setup, so a script fails at the step that
 * needs it.
 */
export async function connection(headers, name, kind, accounts, at) {
  const onlySandbox = !accounts.live;
  const made = await send('POST', '/v1/apps', headers, { name, authKind: kind, signIn: 'team', sandbox: onlySandbox });
  if (made.status !== 201) throw new Error(`creating ${name}: ${made.status}`);
  const first = await keys(headers, made.data, onlySandbox ? accounts.sandbox : accounts.live, at, name);
  // A key account reads Not signed in, with no Test now on its row, until a test of it has passed (records.py
  // account_state), so its first test runs here as the api layer runs it. A wrong key's first test fails and the row
  // keeps no Test now.
  if (KEY_KINDS.has(kind)) {
    const tested = await send('POST', `${accountPath(first)}/test`, headers, { account: 'team' });
    if (tested.status !== 200) throw new Error(`testing ${name}: ${tested.status}`);
  }
  if (onlySandbox || !accounts.sandbox) return first;
  const added = await send('POST', `/v1/apps/${encodeURIComponent(first.id)}/accounts`, headers, { name: `${name} sandbox`, sandbox: true });
  if (added.status !== 201) throw new Error(`adding ${name}'s sandbox account: ${added.status}`);
  return { ...first, sandboxAccount: await keys(headers, added.data, accounts.sandbox, at, `${name} sandbox`) };
}

/**
 * Saves new keys on an account that is already set up, as its api layer replaces a token: the account is read again
 * first, because a test since its setup moved its revision. The account's last test result stays as it was.
 */
export async function replaceKeys(headers, account, body, at) {
  const now = await send('GET', accountPath(account), headers);
  if (now.status !== 200) throw new Error(`reading ${account.name}: ${now.status}`);
  return keys(headers, now.data, body, at, `${account.name}'s new keys`);
}

/**
 * Opens the app's page and runs Test now from the Accounts tab's row menu: the team's default account, or with
 * `{ own: true }` the caller's own sign-in. Answers the test's status from the service's answer and what the page said
 * of it (the toast: whether it works, the HTTP status, the reason and whose sign-in it used).
 */
export async function testTeamAccount(page, consoleUrl, account, { own = false } = {}) {
  await page.goto(`${consoleUrl}/integrations/apps/${encodeURIComponent(account.appId)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const menu = page.locator(own ? '[data-testid^="account-menu-"][data-mine="true"]' : '[data-testid^="account-menu-"][data-default="true"]').first();
  await menu.waitFor({ timeout: 90_000 });
  await menu.click();
  const item = page.getByRole('menuitem', { name: 'Test now' });
  if (!(await item.waitFor({ timeout: 10_000 }).then(() => true, () => false))) {
    const state = ((await page.locator('[data-testid^="account-state-"]').first().innerText().catch(() => '')) ?? '').trim();
    return { status: null, said: `no Test now on the row (${state})`, page: ((await page.locator('main').innerText().catch(() => '')) ?? '').replace(/\s+/g, ' ') };
  }
  const answered = page.waitForResponse((r) => r.request().method() === 'POST' && /\/accounts\/[^/]+\/test$/.test(r.url()), { timeout: 60_000 }).catch(() => undefined);
  await item.click();
  const res = await answered;
  const health = res ? ((await res.json().catch(() => ({}))).data?.health ?? {}) : {};
  const toast = page.locator('[data-sonner-toast]').last();
  await toast.waitFor({ timeout: 30_000 }).catch(() => {});
  const said = ((await toast.innerText().catch(() => '')) ?? '').replace(/\s+/g, ' ');
  return {
    status: health.status ?? null,
    said: health.status === 'ok' ? said : `Failed ${said}`,
    page: ((await page.locator('main').innerText().catch(() => '')) ?? '').replace(/\s+/g, ' '),
  };
}

/**
 * The Connect window's sign-in, as an admin starts it, resolving with the sign-in window. A window that turns the app
 * on saves the team's setting on Turn on and opens no sign-in, so its sign-in is the saved state's Connect button;
 * any other Connect window signs in from its own main button.
 */
export async function openSignIn(page) {
  const main = page.getByTestId('connect-window-authorize');
  if ((((await main.innerText({ timeout: 10_000 }).catch(() => '')) ?? '').trim()) === 'Turn on') {
    await main.click();
    await page.getByTestId('connect-window-result').waitFor({ timeout: 60_000 });
  }
  return (await Promise.all([page.waitForEvent('popup', { timeout: 60_000 }), (await signInButton(page)).click()]))[0];
}

/** The button that starts or retries the window's sign-in: the saved state's Connect once the app is on, else the main one. */
export async function signInButton(page) {
  const after = page.getByTestId('connect-window-connect-mine');
  return (await after.isVisible().catch(() => false)) ? after : page.getByTestId('connect-window-authorize');
}

/** Leaves the Connect window: Cancel before anything is saved, Done once a turn-on saved the team's setting. */
export async function leaveConnectWindow(page) {
  const done = page.getByTestId('connect-window-done');
  await ((await done.isVisible().catch(() => false)) ? done : page.getByTestId('connect-window-cancel')).click();
}
