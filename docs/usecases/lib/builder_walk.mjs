// What the walks of the skill page and the agent page share: setting records up through the API, signed-in pages whose
// errors and failed requests are collected, and a short wait on a condition.
import { PASSWORD, agents } from './workflow_ui.mjs';

/** Sends `body` to agents-service as `headers` and returns the answer's data; an answer without data stops the walk. */
export const maker = (headers) => async (path, body, method = 'POST') => {
  const res = await fetch(`${agents}${path}`, { method, headers, body: JSON.stringify(body) });
  const json = await res.json();
  if (!json.data) throw new Error(`setup ${path}: ${res.status} ${JSON.stringify(json).slice(0, 300)}`);
  return json.data;
};

/** True once `ok()` holds, asked every 50 ms for at most `ms`. */
export async function waitFor(ok, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await ok()) return true;
    await new Promise((r) => setTimeout(r, 50));
  }
  return false;
}

/** The pages of one walk. `errors` and `failed` collect what goes wrong on every page signed in or watched here. */
export function pagesOf(browser, consoleUrl) {
  const errors = [];
  const failed = [];
  // `abortingSpecSave` is true only while a step aborts the agent's spec save on purpose; the one request it fails is
  // excused, nothing else.
  const walk = { errors, failed, abortingSpecSave: false };
  const abortedOnPurpose = (r) => walk.abortingSpecSave && r.method() === 'PUT' && /\/v1\/agents\/[^/]+\/spec$/.test(r.url()) && r.failure()?.errorText === 'net::ERR_FAILED';
  const watch = (page, who) => {
    page.on('pageerror', (e) => errors.push(`${who}: ${e.message} ${(e.stack ?? '').split('\n').slice(1, 4).join(' ')}`));
    // React's warnings arrive as a format string with `%s`; the arguments name the components.
    page.on('console', (m) => {
      if (m.type() !== 'error' || /Failed to load resource/.test(m.text())) return;
      const at = errors.push(`${who}: ${m.text()}`) - 1;
      void Promise.all(m.args().map((a) => a.jsonValue().catch(() => '?'))).then((args) => (errors[at] = `${who}: ${args.map(String).join(' | ').slice(0, 600)}`));
    });
    // A reply's stream is closed by the browser when the page is resized or left after the reply ended; that is not a failure.
    // So is a link's prefetch (`_rsc`) the browser drops when the page is left before it answers.
    // Likewise a static chunk or a GET the browser cancels when the walk navigates away; only ERR_ABORTED is excused.
    const dropped = (r) => (r.method() === 'POST' && /\/(?:chat\/threads\/[^/]+\/messages|v1\/threads\/[^/]+\/runs\/stream)$/.test(r.url())) || (r.method() === 'POST' && /\/v1\/skills\/[^/]+\/text$/.test(r.url()) && r.failure()?.errorText === 'net::ERR_ABORTED') || ((/[?&]_rsc=/.test(r.url()) || /\/_next\/static\//.test(r.url()) || r.method() === 'GET') && r.failure()?.errorText === 'net::ERR_ABORTED');
    page.on('requestfailed', (r) => !dropped(r) && !abortedOnPurpose(r) && failed.push(`${who}: ${r.method()} ${r.url()} ${r.failure()?.errorText}`));
    // A save refused because someone else saved first (409) is the step under test, for the agent and the skill draft.
    const stale = (r) => r.status() === 409 && ((r.request().method() === 'PUT' && /\/v1\/agents\/[^/]+\/spec$/.test(r.url())) || (r.request().method() === 'PUT' && /\/v1\/skills\/[^/]+\/draft$/.test(r.url())));
    // The walk's policy change ends the pages' tokens, so a page's next call answers 401 and the console renews the
    // token and sends it again (request-identity.ts). Such a 401 fails the walk only if that resend never succeeds.
    page.on('response', (r) => {
      const call = `${who}: ${r.request().method()} ${r.url()}`;
      if (r.status() === 401) renewed.set(call, (renewed.get(call) ?? 0) + 1);
      else if (r.status() < 300 && renewed.get(call)) renewed.set(call, renewed.get(call) - 1);
      else if (r.status() >= 400 && !stale(r)) failed.push(`${who}: ${r.status()} ${r.request().method()} ${r.url()}`);
    });
  };
  const renewed = new Map();
  const unrenewed = () => [...renewed].filter(([, n]) => n > 0).map(([call]) => `401 never resent with success: ${call}`);
  const signIn = async (email) => {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
    watch(page, email.split('@')[0]);
    await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByLabel('Email').fill(email);
    await page.getByLabel('Password').fill(PASSWORD);
    await page.getByRole('button', { name: /^Sign in/ }).first().click();
    await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
    return page;
  };
  return Object.assign(walk, { watch, signIn, unrenewed });
}
