// uc-628 An admin turns an app on in one window, ui layer: docs/usecases/tools-service/turn-on-in-one-window.md.
// Priya turns Salesforce and GitHub on in the one Turn on window at 1280 and 390, against the fake Salesforce (on its
// My Domain) and the plugins repo's fake GitHub. Turn on saves the team's setting and opens no sign-in window; her own
// sign-in is the optional Connect my account after it. Ravi, a viewer, sees no Connect and who can; and James's first
// chat with the team's assistant asks him for his own Salesforce account. Before that, a member and an admin open an
// app the team has not set up from Connectors › Mine and never reach a 404. Screenshots go to the evidence folder.
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createInterface } from 'node:readline';
import { join } from 'node:path';

import { AGENTS_PORT, PLATFORM_PORT, ROOT, TOOLS_PORT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const agentsUrl = `http://127.0.0.1:${AGENTS_PORT}`;
const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const PASSWORD = 'northfield-demo';
const SHOTS = evidenceDir('628', 'uc');
const PLUGINS = join(process.env.OPS_PLUGINS_REPO || join(ROOT, '..', 'ops-ai-plugins'), 'plugins');
const LIB = join(ROOT, 'docs/usecases/lib');

async function startFake(name, script, args = []) {
  const child = spawn('uv', ['run', '--quiet', '--directory', join(ROOT, 'services/agents-service'), 'python', script, ...args], { stdio: ['pipe', 'pipe', 'inherit'], env: { ...process.env, PYTHONPATH: LIB } });
  const line = await new Promise((resolve, reject) => {
    createInterface({ input: child.stdout }).once('line', resolve);
    child.once('exit', (code) => reject(new Error(`${name} exited with ${code}`)));
  });
  return { name, child, info: JSON.parse(line) };
}

async function stopFake(fake) {
  if (!fake || fake.child.exitCode !== null) return;
  const exited = new Promise((resolve) => fake.child.once('exit', resolve));
  if (fake.serves) fake.child.kill('SIGTERM');
  else fake.child.stdin.end();
  const timer = setTimeout(() => fake.child.kill('SIGTERM'), 20_000);
  await exited;
  clearTimeout(timer);
}

const fakes = [];
try {
  const github = await startFake('fake GitHub', join(PLUGINS, 'github/tests/fake_github.py'), ['--dir', mkdtempSync(join(tmpdir(), 'uc628-github-'))]);
  github.serves = true;
  fakes.push(github);
  const sf = await startFake('fake Salesforce', join(LIB, 'fake_salesforce.py'));
  fakes.push(sf);
  const caDir = mkdtempSync(join(tmpdir(), 'uc628-ca-'));
  const caFile = join(caDir, 'fakes.crt');
  writeFileSync(caFile, [github.info.ca, sf.info.settings.OPS_EGRESS_CA_FILE].map((f) => readFileSync(f, 'utf8')).join('\n'));
  const resolve = { ...github.info.resolve, ...JSON.parse(sf.info.settings.OPS_EGRESS_RESOLVE) };
  const hosts = [...github.info.hosts, ...sf.info.hosts];
  const ranges = [...new Set([github.info.range, sf.info.range])];

  const APPS = [
    { id: 'plugin:opsai.salesforce', name: 'Salesforce', place: new URL(sf.info.login_url).host, allow: (popup) => mockAllow(popup, 'acme.integration'), ready: (popup) => popup.locator('input[name=username]').waitFor({ timeout: 60_000 }) },
    // The fake GitHub's own addresses, typed under More options as uc-625 does: the real one is github.com.
    { id: 'plugin:opsai.github', name: 'GitHub', settings: github.info.settings, allow: (popup) => popup.getByRole('button', { name: 'Authorize' }).click({ timeout: 60_000 }), ready: (popup) => popup.getByRole('button', { name: 'Authorize' }).waitFor({ timeout: 60_000 }) },
  ];

  async function mockAllow(popup, user) {
    const name = popup.locator('input[name=username]');
    await name.waitFor({ timeout: 60_000 });
    await name.fill(user);
    await popup.locator('input[type=submit], button[type=submit]').first().click();
  }

  const tokenFor = async (email) => (await (await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
  const as = (token, team) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': team, 'Content-Type': 'application/json' });
  const call = async (base, method, path, headers, body) => {
    const r = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    const json = await r.json().catch(() => null);
    return { status: r.status, data: json?.data };
  };

  async function signedIn(browser, consoleUrl, email, width) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, ignoreHTTPSErrors: true });
    for (const host of hosts) {
      await context.route(`https://${host}/**`, async (route) => {
        const u = new URL(route.request().url());
        const response = await route.fetch({ url: `https://${resolve[host]}${u.pathname}${u.search}`, headers: { ...route.request().headers(), host }, maxRedirects: 0 });
        await route.fulfill({ response });
      });
    }
    const page = await context.newPage();
    page.errors = [];
    page.on('pageerror', (e) => page.errors.push(e.message));
    await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByLabel('Work email').fill(email, { timeout: 120_000 });
    await page.getByLabel('Password').fill(PASSWORD);
    await page.getByTestId('login-submit').click();
    await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
    return page;
  }

  async function step(name, body, page) {
    try {
      await body();
    } catch (e) {
      await page?.screenshot({ path: join(SHOTS, `failed-${name.replace(/\W+/g, '-').slice(0, 40)}.png`) }).catch(() => {});
      check(name, false, `${String(e).slice(0, 300)} at ${page?.url() ?? 'no page'}`);
    }
  }

  await withUiStack(
    async (consoleUrl) => {
      mkdirSync(SHOTS, { recursive: true });
      const sam = as(await tokenFor('s.adeyemi@harborpine.example'), 'team_security');
      const priya = as(await tokenFor('p.shah@harborpine.example'), 'team_ops');
      for (const host of hosts) await call(tools, 'POST', '/v1/egress/hosts', sam, { value: host, note: 'uc-628' });
      for (const range of ranges) await call(tools, 'POST', '/v1/egress/ranges', sam, { value: range, note: 'uc-628' });
      const browser = await chromium.launch();
      const errors = [];
      try {
        // Before any app is on: on Connectors › Mine an app the team has not set up never leads anywhere that is
        // not there. A member reads that it is not set up and whom to ask, and stays on Mine; an admin's Turn on opens
        // the app's own page.
        const sfId = APPS[0].id;
        const notFound = (text) => /404|could not be found|page not found/i.test(text);
        for (const [who, email] of [['member', 'r.menon@harborpine.example'], ['admin', 'p.shah@harborpine.example']]) {
          const page = await signedIn(browser, consoleUrl, email, 1280);
          await step(`0 ${who}: a Mine card for an app the team has not set up opens a real state, never a 404`, async () => {
            await page.goto(`${consoleUrl}/work/connections`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            const card = page.getByTestId(`connector-${sfId}`);
            await card.waitFor({ timeout: 90_000 });
            const cardText = (await card.innerText()).replace(/\s+/g, ' ');
            // A card opens the app's own page; its text says what the app's state is and who sets it up.
            await page.getByTestId(`connector-open-${sfId}`).click();
            await page.waitForURL((u) => u.pathname.startsWith('/work/connections/'), { timeout: 30_000 });
            await page.locator('main').waitFor({ timeout: 30_000 });
            const sheetText = ((await page.locator('main').innerText()) ?? '').replace(/\s+/g, ' ');
            const adminLinks = await page.locator('main a[href^="/data/connectors/"]').count();
            await page.screenshot({ path: join(SHOTS, `mine-not-set-up-${who}.png`), fullPage: true });
            if (who === 'member') {
              check(`0 member: the card and its details say it is not set up and to ask an admin, with no way onto the admin page`, /Not set up for your team yet/.test(cardText) && /Ask an admin/.test(cardText) && adminLinks === 0 && new URL(page.url()).pathname === `/work/connections/${encodeURIComponent(sfId)}`, { cardText, sheetText: sheetText.slice(0, 300), adminLinks, at: page.url() });
            } else {
              await page.goto(`${consoleUrl}/work/connections`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
              await page.getByTestId(`connector-turn-on-${sfId}`).click();
              await page.waitForURL((u) => u.pathname.startsWith('/data/connectors/'), { timeout: 60_000 });
              await page.getByTestId('app-connect').waitFor({ timeout: 60_000 });
              const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ');
              const action = (await page.getByTestId('app-connect').innerText()).trim();
              check(`0 admin: Turn on on the card opens the app's page, which offers Turn on, never a 404`, new URL(page.url()).pathname === `/data/connectors/${encodeURIComponent(sfId)}` && !notFound(body) && action === 'Turn on', { adminLinks, at: page.url(), action, body: body.slice(0, 200) });
            }
          }, page);
          errors.push(...page.errors);
          await page.context().close();
        }
        // Salesforce on with the team's account only, which nobody has signed in yet: chat shows a card naming
        // Salesforce, offering whoever manages the team's apps Connect the team account and anyone else Ask an admin.
        const teamCard = async (email, team = 'team_ops') => {
          const page = await signedIn(browser, consoleUrl, email, 1280);
          const thread = (await call(agentsUrl, 'POST', '/v1/chat/threads', as(await tokenFor(email), team), { kbIds: [] })).data;
          await page.goto(`${consoleUrl}/chat/${thread.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const box = page.getByRole('textbox', { name: 'Message' });
          await box.waitFor({ timeout: 120_000 });
          await box.fill('What is the status of Salesforce case 00044818?');
          await page.getByRole('button', { name: 'Send', exact: true }).click();
          const card = page.getByTestId('app-off-card');
          await card.waitFor({ timeout: 120_000 });
          await page.waitForTimeout(1500);
          const seen = { state: await card.getAttribute('data-state'), text: (await card.innerText()).replace(/\s+/g, ' '), connect: await page.getByTestId('app-off-turn-on').count(), ask: await page.getByTestId('app-off-ask').count() };
          await page.screenshot({ path: join(SHOTS, `team-account-card-${email.split('@')[0]}.png`), fullPage: true });
          errors.push(...page.errors);
          await page.context().close();
          return seen;
        };
        await step('0c with the team account not signed in, chat offers an admin Connect the team account and a member Ask an admin', async () => {
          const on = await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(sfId)}/team`, priya, { enabled: true, signIn: 'team', settings: { login_url: sf.info.login_url } });
          await call(agentsUrl, 'POST', '/v1/team-assistant/app-tools', priya, { moduleIds: on.data?.moduleIds ?? [] });
          const admin = await teamCard('p.shah@harborpine.example');
          const member = await teamCard('r.menon@harborpine.example');
          const ok = (x) => x.state === 'needs_sign_in' && /Salesforce/.test(x.text) && !/this app/i.test(x.text);
          check('0c with the team account not signed in, chat offers an admin Connect the team account and a member Ask an admin',
            on.status === 200 && ok(admin) && /Sign in the team login/.test(admin.text) && admin.connect === 1 && ok(member) && member.ask === 1 && member.connect === 0,
            { status: on.status, admin, member });
          // Back to off with no account, so the next steps meet Salesforce as a first turn-on.
          const card = ((await call(tools, 'GET', `/v1/apps?ids=${encodeURIComponent(sfId)}`, priya)).data?.data ?? []).find((c) => c.id === sfId);
          await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(sfId)}/team`, priya, { enabled: false });
          if (card?.connectionId) await call(tools, 'DELETE', `/v1/apps/${encodeURIComponent(sfId)}/accounts/${card.connectionId}`, priya);
        });
        // Salesforce on for the team, each person signing in, and nobody signed in yet (no instance): James's chat still
        // gets a Connect card naming Salesforce, never a bare error (the gateway's refusal names the account and app).
        const james0 = await signedIn(browser, consoleUrl, 'j.richardson@harborpine.example', 1280);
        await step('0b with nobody signed in yet, James’s chat shows a Connect card naming Salesforce', async () => {
          const on = await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(sfId)}/team`, priya, { enabled: true, signIn: 'person', settings: { login_url: sf.info.login_url } });
          await call(agentsUrl, 'POST', '/v1/team-assistant/app-tools', priya, { moduleIds: on.data?.moduleIds ?? [] });
          const thread = (await call(agentsUrl, 'POST', '/v1/chat/threads', as(await tokenFor('j.richardson@harborpine.example'), 'team_ops'), { kbIds: [] })).data;
          await james0.goto(`${consoleUrl}/chat/${thread.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const box = james0.getByRole('textbox', { name: 'Message' });
          await box.waitFor({ timeout: 120_000 });
          await box.fill('What is the status of Salesforce case 00044818?');
          await james0.getByRole('button', { name: 'Send', exact: true }).click();
          const card = james0.getByTestId('connection-required');
          await card.waitFor({ timeout: 120_000 });
          await james0.getByTestId('connection-connect').waitFor({ timeout: 120_000 });
          const text = (await card.innerText()).replace(/\s+/g, ' ');
          await james0.screenshot({ path: join(SHOTS, 'no-instance-connect-card.png'), fullPage: true });
          check('0b with nobody signed in yet, James’s chat shows a Connect card naming Salesforce', on.status === 200 && /Salesforce/.test(text) && /Sign in to Salesforce/.test(text) && !/this app/i.test(text), { status: on.status, text: text.slice(0, 300) });
        }, james0);
        errors.push(...james0.errors);
        await james0.context().close();
        for (const width of [1280, 390]) {
          for (const app of APPS) {
            const tag = `${app.name.toLowerCase()}-${width}`;
            // Each width starts from the app off, as an admin first meets it.
            const card = ((await call(tools, 'GET', `/v1/apps?ids=${encodeURIComponent(app.id)}`, priya)).data?.data ?? []).find((c) => c.id === app.id);
            if (card?.connectionId) {
              await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(app.id)}/team`, priya, { enabled: false });
              await call(tools, 'DELETE', `/v1/apps/${encodeURIComponent(app.id)}/accounts/${card.connectionId}`, priya);
            }
            const page = await signedIn(browser, consoleUrl, 'p.shah@harborpine.example', width);
            await step(`1 ${tag}: the Turn on window asks where you sign in and whose account, with the assistant box ticked`, async () => {
              await page.goto(`${consoleUrl}/data/connectors`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
              await page.getByTestId(`connect-${app.id}`).click({ timeout: 90_000 });
              const win = page.getByTestId('connect-window');
              await win.waitFor({ timeout: 30_000 });
              const title = (await win.getByRole('heading').first().innerText()).trim();
              const whose = await win.getByTestId('connect-window-whose').isVisible().catch(() => false);
              const assistant = await win.getByTestId('connect-window-assistant').getAttribute('data-state');
              const test = await win.getByTestId('connect-window-test-account').isVisible().catch(() => false);
              if (app.place) {
                await win.getByTestId('connect-window-place-login_url').click();
                await page.getByTestId('connect-window-place-login_url-other').click();
                await win.getByTestId('connect-window-place-login_url-host').fill(app.place);
              }
              await page.screenshot({ path: join(SHOTS, `turn-on-${tag}.png`), fullPage: true });
              for (const [name, value] of Object.entries(app.settings ?? {})) {
                if (!(await win.getByTestId(`connect-window-setting-${name}`).isVisible())) await win.getByTestId('connect-window-more').click();
                await win.getByTestId(`connect-window-setting-${name}`).fill(value);
              }
              const button = (await page.getByTestId('connect-window-authorize').innerText()).trim();
              check(`1 ${tag}: the Turn on window asks where you sign in and whose account, with the assistant box ticked`, title === `Turn on ${app.name} for Operations` && whose && assistant === 'checked' && !test && button === 'Turn on', { title, whose, assistant, test, button });
              // Turn on saves the team's setting and stops: no sign-in window opens, and the saved state says what
              // members do next.
              const popups = [];
              page.on('popup', (p) => popups.push(p.url()));
              await page.getByTestId('connect-window-authorize').click();
              const result = win.getByTestId('connect-window-result');
              await result.waitFor({ timeout: 60_000 });
              await page.waitForTimeout(3000);
              const saved = (await result.innerText()).replace(/\s+/g, ' ');
              const after = ((await call(tools, 'GET', `/v1/apps?ids=${encodeURIComponent(app.id)}`, priya)).data?.data ?? []).find((c) => c.id === app.id);
              await page.screenshot({ path: join(SHOTS, `saved-${tag}.png`), fullPage: true });
              check(`2 ${tag}: Turn on saves the team's setting and opens no sign-in window`, popups.length === 0 && Boolean(after?.connectionId) && new RegExp(`Saved\\. ${app.name} is on for Operations`).test(saved) && /\d+ read tools? added/.test(saved) && /Members connect their own account from Connectors › Mine|team’s .* account once someone connects it/.test(saved), { popups, connectionId: after?.connectionId, saved });
              // Connecting her own account is the optional second step.
              const [popup] = await Promise.all([page.waitForEvent('popup', { timeout: 60_000 }), win.getByTestId('connect-window-connect-mine').click()]);
              await app.ready(popup).catch(async (e) => {
                await popup.screenshot({ path: join(SHOTS, `failed-sign-in-page-${tag}.png`) }).catch(() => {});
                throw new Error(`${String(e).split('\n')[0]}; the sign-in window is at ${popup.url()}: ${((await popup.locator('body').innerText().catch(() => '')) ?? '').slice(0, 200)}`);
              });
              await app.allow(popup);
              await popup.waitForEvent('close', { timeout: 60_000 }).catch(() => undefined);
              await win.getByText(/Connected as/).waitFor({ timeout: 60_000 });
              const said = (await result.innerText()).replace(/\s+/g, ' ');
              await page.screenshot({ path: join(SHOTS, `turned-on-${tag}.png`), fullPage: true });
              check(`2b ${tag}: Connect my account signs her in, and the window says who is connected and that the assistant has the read tools`, /Connected as/.test(said) && /\d+ read tools? added/.test(said) && /(given to|already)|Ops Assistant/.test(said) && !/write tool[s]? added/.test(said), said);
              await page.getByTestId('connect-window-done').click();
            }, page);
            errors.push(...page.errors);
            await page.context().close();
          }
          const ravi = await signedIn(browser, consoleUrl, 'r.menon@harborpine.example', width);
          await step(`3 ${width}: a viewer cannot turn an app on: the app's page offers only signing in from Mine`, async () => {
            // A viewer's My connections offers no Turn on: the team's setup is not theirs, so the card only says to ask an admin.
            await ravi.goto(`${consoleUrl}/work/connections`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
            await ravi.getByTestId('connectors').waitFor({ timeout: 60_000 });
            const turnOn = await ravi.locator('[data-testid^="connector-turn-on-"]').count();
            const connect = await ravi.getByTestId('app-connect').count();
            await ravi.screenshot({ path: join(SHOTS, `viewer-${width}.png`), fullPage: true });
            check(`3 ${width}: a viewer cannot turn an app on: My connections offers no Turn on`, turnOn === 0 && connect === 0, { turnOn, connect });
          }, ravi);
          errors.push(...ravi.errors);
          await ravi.context().close();
        }
        const james = await signedIn(browser, consoleUrl, 'j.richardson@harborpine.example', 1280);
        await step('4 James’s first chat with the team’s assistant asks for his own Salesforce account', async () => {
          // The Turn on window's default sign-in is the team account, so a first chat after a default turn-on runs as the
          // team and shows no card. Salesforce is turned on again per person, as step 0b does, so a person who has not
          // connected is the one the Connect card is for. The app goes off and its account is removed first, as step 0c
          // does, so this is a first turn-on.
          const was = ((await call(tools, 'GET', `/v1/apps?ids=${encodeURIComponent(sfId)}`, priya)).data?.data ?? []).find((c) => c.id === sfId);
          await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(sfId)}/team`, priya, { enabled: false });
          if (was?.connectionId) await call(tools, 'DELETE', `/v1/apps/${encodeURIComponent(sfId)}/accounts/${was.connectionId}`, priya);
          const on = await call(tools, 'PUT', `/v1/apps/${encodeURIComponent(sfId)}/team`, priya, { enabled: true, signIn: 'person', settings: { login_url: sf.info.login_url } });
          await call(agentsUrl, 'POST', '/v1/team-assistant/app-tools', priya, { moduleIds: on.data?.moduleIds ?? [] });
          check('4 setup: Salesforce is turned on again per person', on.status === 200, { status: on.status });
          const thread = (await call(agentsUrl, 'POST', '/v1/chat/threads', as(await tokenFor('j.richardson@harborpine.example'), 'team_ops'), { kbIds: [] })).data;
          await james.goto(`${consoleUrl}/chat/${thread.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const box = james.getByRole('textbox', { name: 'Message' });
          await box.waitFor({ timeout: 120_000 });
          await box.fill('What is the status of Salesforce case 00044818?');
          await james.getByRole('button', { name: 'Send', exact: true }).click();
          const card = james.getByTestId('connection-required');
          await card.waitFor({ timeout: 120_000 });
          // Connect is offered once the reply has finished streaming; the card shows before it.
          await james.getByTestId('connection-connect').waitFor({ timeout: 120_000 });
          const text = (await card.innerText()).replace(/\s+/g, ' ');
          await james.screenshot({ path: join(SHOTS, 'first-chat-connect-card.png'), fullPage: true });
          check('4 James’s first chat with the team’s assistant asks for his own Salesforce account', /Salesforce/.test(text) && /Sign in to Salesforce/.test(text), text.slice(0, 300));
        }, james);
        errors.push(...james.errors);
        check('5 no page errors', errors.length === 0, errors.slice(0, 3));
      } finally {
        await browser.close();
      }
    },
    {
      // demo: chat turns run through models-service on the fake OpenAI with the demo's rules, which call
      // salesforce_query for a case's status.
      demo: true,
      platform: true,
      tools: {
        gateway: true,
        env: {
          OPS_EGRESS_CA_FILE: caFile,
          OPS_EGRESS_RESOLVE: JSON.stringify(resolve),
          OPS_PLUGINS: 'true',
          OPS_PLUGIN_PATHS: JSON.stringify([join(PLUGINS, 'github/src/ops_plugin_github'), join(PLUGINS, 'salesforce/src/ops_plugin_salesforce')]),
          OPS_PLUGIN_CLIENTS: JSON.stringify({ 'opsai.github': { id: github.info.client_id, secret: github.info.client_secret }, 'opsai.salesforce': { id: 'ops-ai-acme', secret: 'acme-connected-app-secret' } }),
        },
      },
    },
  );
} finally {
  for (const fake of fakes) await stopFake(fake);
}
finish();
