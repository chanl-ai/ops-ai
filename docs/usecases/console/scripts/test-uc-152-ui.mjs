// uc-152 the live settings follow the approved tree, ui layer: docs/usecases/console/settings-tree-live.md.
// Signed in through platform-service as Sam (Security admin). Settings has its own sidebar; a moved page answers at its
// new route and its old route redirects to it.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

// The pages still on sample data are off on an install without the sample_settings flag, which this stack is:
// their routes answer not found and no link offers them (step 5). uc-125 turns the flag on to check their notice.
const HIDDEN = ['/settings/workspace/usage', '/settings/team/notifications', '/settings/team/webhooks', '/settings/policies/gates', '/settings/account/security', '/data/wiki', '/data/wiki/collections'];

// Old route -> new route, one entry per page moved so far.
const MOVED = [
  ['/settings/publish-reviews', '/settings/policies/publish-reviews'],
  ['/settings/general', '/settings/team'],
  ['/account', '/settings/account'],
  ['/settings/secrets', '/data/secrets'],
  ['/settings/egress', '/settings/security/egress'],
  ['/settings/sign-in', '/settings/security/sign-in'],
  ['/settings/api-keys', '/settings/team/api-keys'],
  ['/settings/storage', '/settings/workspace/storage'],
];

const signIn = async (browser, consoleUrl, email = 's.adeyemi@harborpine.example') => {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  page.errors = [];
  page.on('pageerror', (e) => page.errors.push(e.message));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
};

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    try {
      const sam = await signIn(browser, consoleUrl);

      // Inside settings the app sidebar is replaced by the settings sidebar: back arrow, Find, groups, My account.
      await sam.goto(`${consoleUrl}/settings/workspace/storage`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('page-header').waitFor({ timeout: 120_000 });
      const shell = {
        back: await sam.getByRole('link', { name: 'Back to the console' }).count(),
        find: await sam.getByTestId('settings-find').count(),
        appNav: await sam.getByRole('link', { name: 'Human Tasks', exact: true }).count(),
        groups: await sam.locator('[data-sidebar="group-label"]').allInnerTexts(),
        mine: await sam.getByRole('link', { name: 'My account', exact: true }).count(),
        roleSwitch: await sam.locator('[data-sidebar="sidebar"]').getByRole('combobox').or(sam.getByLabel(/drawn for the role/i)).count(),
      };
      check('settings has its own sidebar: back arrow, Find, Workspace, Team and Govern, My account, and no role switch', shell.back === 1 && shell.find === 1 && shell.appNav === 0 && ['Workspace', 'Team', 'Govern'].every((g) => shell.groups.includes(g)) && shell.mine === 1 && shell.roleSwitch === 0, shell);

      // F focuses Find, a search names the page and opens it.
      await sam.locator('body').click({ position: { x: 700, y: 500 } });
      await sam.keyboard.press('f');
      await sam.keyboard.type('storage');
      const hit = sam.getByTestId('settings-find-results').getByRole('link', { name: /Storage/ });
      const found = await hit.waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await hit.click();
      await sam.waitForURL(/\/settings\/(workspace\/)?storage/, { timeout: 30_000 });
      check('F focuses Find and a search opens the page', found);

      // Secrets live on Data › Secrets: the old address opens its Secrets tab, with Add secret there once.
      await sam.goto(`${consoleUrl}/settings/secrets`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('secrets-add').waitFor({ timeout: 120_000 });
      const header = {
        title: await sam.getByTestId('page-title').first().innerText(),
        add: await sam.getByRole('button', { name: 'Add secret' }).count(),
      };
      check('Secrets opens on Data › Secrets, which names itself in the page header, with its Add secret button there once', header.title === 'Secrets' && header.add === 1, header);

      // The secret picker: a builder picks an existing secret as a header value and has no Add option; a Security admin has it.
      const tools = `http://127.0.0.1:${TOOLS_PORT}`;
      const tok = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
      const tag = Math.random().toString(36).slice(2, 6);
      const S = { Authorization: `Bearer ${await tok('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security', 'Content-Type': 'application/json' };
      const J = { Authorization: `Bearer ${await tok('j.richardson@harborpine.example')}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      // A secret belongs to one team, so it is made in team_ops, where James builds, by that team's admin.
      const P = { Authorization: `Bearer ${await tok('p.shah@harborpine.example')}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const KEY = `PICK_${tag.toUpperCase()}`;
      await fetch(`${tools}/v1/secrets`, { method: 'POST', headers: P, body: JSON.stringify({ name: KEY, value: 'not-a-key' }) });
      await fetch(`${tools}/v1/egress/hosts`, { method: 'POST', headers: S, body: JSON.stringify({ value: `pick-${tag}.bank.example`, note: 'uc-152' }) });
      const made = await (await fetch(`${tools}/v1/tool-modules/blank`, { method: 'POST', headers: J, body: JSON.stringify({ displayName: `Pick ${tag}`, name: `pick-${tag}`, type: 'http' }) })).json();
      const opName = `get_pick_${tag}`;
      await fetch(`${tools}/v1/tool-modules/${made.data.id}/operations`, { method: 'POST', headers: J, body: JSON.stringify({ name: opName, description: '', access: 'read', method: 'GET', url: `https://pick-${tag}.bank.example/v1/x` }) });
      const james = await signIn(browser, consoleUrl, 'j.richardson@harborpine.example');
      await james.goto(`${consoleUrl}/tools/${made.data.id}/operations/${opName}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // Headers are a tab of the REST tool page.
      await james.getByRole('tab', { name: 'Headers' }).click({ timeout: 120_000 });
      await james.getByRole('button', { name: 'Add header' }).click({ timeout: 120_000 });
      await james.getByRole('button', { name: 'Insert a secret as the header value' }).first().click();
      const addOption = await james.getByRole('option', { name: 'Add a secret' }).count();
      await james.getByRole('option', { name: KEY }).click();
      const value = await james.getByLabel('Header value').first().inputValue();
      // Whether Add a secret shows follows the server's grid for him, not a role named in the console.
      const perms = (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/me/permissions`, { headers: { Authorization: `Bearer ${await tok('j.richardson@harborpine.example')}` } })).json()).data;
      const mayAdd = perms.teams.some((t) => t.permissions.some((p) => p.area === 'secrets_egress' && p.action === 'create'));
      check('a builder picks a secret as a header value and is offered Add a secret exactly when the server’s grid lets him', value === `{{${KEY}}}` && (addOption === 1) === mayAdd, { value, addOption, mayAdd });
      // The module's team adds its own secrets, so its admin is the one offered Add a secret there.
      const priya = await signIn(browser, consoleUrl, 'p.shah@harborpine.example');
      await priya.goto(`${consoleUrl}/tools/${made.data.id}/operations/${opName}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await priya.getByRole('tab', { name: 'Headers' }).click({ timeout: 120_000 }).catch(() => undefined);
      await priya.getByRole('button', { name: 'Add header' }).click({ timeout: 120_000 }).catch(() => undefined);
      await priya.getByRole('button', { name: 'Insert a secret as the header value' }).first().click({ timeout: 10_000 }).catch(() => undefined);
      const adminAdd = await priya.getByRole('option', { name: 'Add a secret' }).count();
      check('the team admin is offered Add a secret in the same picker', adminAdd === 1, { adminAdd });

      // Workspace General holds the workspace's name and Team General the default agent: no sample card on either.
      const general = {};
      for (const [path, held] of [['/settings/workspace', 'workspace-name'], ['/settings/team', 'default-agent-select']]) {
        await sam.goto(`${consoleUrl}${path}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const holds = await sam.getByTestId(held).waitFor({ timeout: 120_000 }).then(() => true, () => false);
        await sam.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => undefined);
        general[path] = { holds, notices: await sam.getByTestId('sample-data-notice').count(), cards: await sam.getByTestId('sample-data-gate').count() };
      }
      check('Workspace General holds the workspace name and Team General the default agent, with no sample card', Object.values(general).every((g) => g.holds && g.notices === 0 && g.cards === 0), general);

      // An agent's menu: what it offers acts on the agent, with no Save as template.
      const agents = `http://127.0.0.1:${AGENTS_PORT}`;
      const agent = (await (await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name: `Menu ${tag}`, role: 'Answers questions' }) })).json()).data;
      await james.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByRole('button', { name: 'More actions' }).click({ timeout: 120_000 });
      await james.getByRole('menuitem', { name: /^Delete agent/ }).waitFor({ timeout: 30_000 });
      const menu = (await james.getByRole('menuitem').allInnerTexts()).map((t) => t.trim());
      const first = await james.getByRole('menu').first().locator('> *').first().getAttribute('role');
      check('an agent’s menu has no Save as template, and starts with something to press', !menu.some((t) => /template/i.test(t)) && first === 'menuitem', { menu, first });
      await james.keyboard.press('Escape');

      // One sidebar row is current: Storage under /settings/workspace/storage, not General.
      await sam.goto(`${consoleUrl}/settings/workspace/storage`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('page-header').waitFor({ timeout: 120_000 });
      const lit = sam.locator('[data-sidebar="menu-button"][data-active="true"], [data-sidebar="menu-sub-button"][data-active="true"]');
      // Rows that need a role appear once the reader's roles load; a Security admin holds the one Storage needs.
      await lit.filter({ hasText: 'Storage' }).first().waitFor({ timeout: 30_000 }).catch(() => {});
      const current = await lit.allInnerTexts();
      check('on Workspace › Storage exactly Storage is the current sidebar row', current.length === 1 && current[0].trim() === 'Storage', current);

      // My memory: its own entry in the settings sidebar (the account tabs are gone), the memory list on it, and no Preview
      // badge (agents-service serves it).
      await sam.goto(`${consoleUrl}/settings/account/memory`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // The box is there before its list is: loading placeholders hold no text, so the list itself (its rows, or that
      // nothing is remembered yet) is waited for.
      const remembered = sam.getByTestId('account-memory').getByTestId('memory-list');
      const listed = await remembered.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const memory = {
        tab: await sam.getByRole('link', { name: 'My memory', exact: true }).count(),
        body: listed && (await remembered.innerText()).trim().length > 0,
        preview: await sam.getByTestId('page-header').getByTestId('preview-badge').count(),
      };
      check('My memory is in the settings sidebar, lists what agents remember and carries no Preview badge', memory.tab > 0 && memory.body && memory.preview === 0, memory);

      // Each moved page answers at its new route and the old route redirects to it.
      const seen = {};
      for (const [from, to] of MOVED) {
        await sam.goto(`${consoleUrl}${from}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await sam.getByTestId('page-header').waitFor({ timeout: 120_000 });
        seen[from] = new URL(sam.url()).pathname === to;
      }
      // Storage is served by files-service, so it keeps no Preview badge at its new route.
      await sam.goto(`${consoleUrl}/settings/workspace/storage`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('page-header').waitFor({ timeout: 120_000 });
      await sam.waitForTimeout(500);
      check('Storage at its new route shows no Preview badge', (await sam.getByTestId('page-header').getByTestId('preview-badge').count()) === 0);
      check('every moved page lives at its new route and its old route redirects there', Object.values(seen).every(Boolean), seen);

      // 5 to 8, one per group of settings pages: a person sees only what their role's cells allow. A page whose data the
      // role may not read says so without asking for that data, and a control they may not use carries the reason the
      // permission check gives (GET /v1/me/why) for the cell it needs, never a role named by the page.
      const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
      const signInApi = async (email) => (await (await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
      const why = async (email, cell) => {
        const [area, action] = [cell.slice(0, cell.lastIndexOf('.')), cell.slice(cell.lastIndexOf('.') + 1)];
        const r = await fetch(`${platform}/v1/me/why?area=${area}&action=${action}`, { headers: { Authorization: `Bearer ${await signInApi(email)}`, 'X-Team-Id': 'team_ops' } });
        return (await r.json()).data;
      };
      const people = {};
      const look = async (email, route) => {
        const page = (people[email] ??= await signIn(browser, consoleUrl, email));
        const refused = [];
        const seen = (r) => {
          if ((r.status() === 401 || r.status() === 403) && ['fetch', 'xhr'].includes(r.request().resourceType())) refused.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
        };
        page.on('response', seen);
        await page.goto(`${consoleUrl}${route}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('page-header').waitFor({ timeout: 120_000 });
        await page.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => undefined);
        await page.waitForTimeout(1_500);
        page.off('response', seen);
        const locks = await page.getByTestId('setting-lock').evaluateAll((els) => els.map((e) => ({ cell: e.getAttribute('data-cell'), text: (e.textContent ?? '').replace(/\s+/g, ' ').trim() })));
        return { route, refused, locks, noAccess: await page.getByTestId('query-forbidden').count() };
      };
      // Every lock names the cell it needs and says what the check says for this person, so it never claims a role.
      const locksSayWhy = async (email, seen) => {
        const bad = [];
        for (const lock of seen.locks) {
          const reason = lock.cell ? (await why(email, lock.cell))?.refusedBy?.reason : undefined;
          if (!reason || !lock.text.includes(reason)) bad.push({ ...lock, reason });
        }
        return seen.locks.length > 0 && bad.length === 0 ? true : { route: seen.route, locks: seen.locks.length, bad };
      };
      // A role that may not read the page's data is told so, and the page asks for nothing it would be refused.
      const shutOut = (seen) => seen.noAccess === 1 && seen.refused.length === 0;
      const RAVI = 'r.menon@harborpine.example';
      const LENA = 'l.brandt@harborpine.example';
      const JAMES = 'j.richardson@harborpine.example';

      const workspace = await look(JAMES, '/settings/workspace');
      const nameLock = workspace.locks.find((l) => l.cell === 'access.manage');
      check('5 Workspace: a builder sees the name locked by the permission it needs in every team, with no role written in', !!nameLock && /every team/.test(nameLock.text) && !/^Only an? /i.test(nameLock.text), workspace);

      const governance = ['/settings/approvals', '/govern/policies', '/settings/policies/publish-reviews'];
      const govViewer = [];
      for (const route of governance) govViewer.push(await locksSayWhy(RAVI, await look(RAVI, route)));
      const govChat = [];
      for (const route of governance) govChat.push(await look(LENA, route));
      check('6 Governance: a viewer reads why each setting is locked, and a chat user is told the page is not theirs without a refused request', govViewer.every((x) => x === true) && govChat.every(shutOut), { viewer: govViewer, chatUser: govChat });

      const egressViewer = await locksSayWhy(RAVI, await look(RAVI, '/settings/security/egress'));
      const egressChat = await look(LENA, '/settings/security/egress');
      check('7 Security: a viewer reads why the allow-list is locked, and a chat user is told it is not theirs without a refused request', egressViewer === true && shutOut(egressChat), { viewer: egressViewer, chatUser: egressChat });

      const sectionsViewer = await locksSayWhy(RAVI, await look(RAVI, '/settings/agent-instructions'));
      const sectionsChat = await look(LENA, '/settings/agent-instructions');
      check('8 Team settings: a viewer reads why agent instructions are locked, and a chat user is told they are not theirs without a refused request', sectionsViewer === true && shutOut(sectionsChat), { viewer: sectionsViewer, chatUser: sectionsChat });

      // 10 to 13 A policy card opens for exactly the people whose change the service takes: a permission held in every
      // team counts, one of the Security team counts for a workspace policy whatever team the console acts in, and a
      // team's own rule asks for the permission in that team. A locked card says why.
      const WANJIRU = 'w.kamau@harborpine.example';
      const PRIYA = 'p.shah@harborpine.example';
      const SAM = 's.adeyemi@harborpine.example';
      const asked = async (email, method, path, body) => {
        const r = await fetch(`${platform}${path}`, { method, headers: { Authorization: `Bearer ${await signInApi(email)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
        return { status: r.status, data: (await r.json().catch(() => ({}))).data };
      };
      // Sam joins Operations as a viewer, with the rights of the Security team only.
      const joined = await asked(WANJIRU, 'POST', '/v1/settings/members/invite', { emails: [SAM], role: 'viewer' });
      const token = joined.data?.invites?.[0]?.token;
      const accepted = await fetch(`${platform}/v1/invites/${token}/accept`, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${await signInApi(SAM)}` }, body: JSON.stringify({ name: 'Sam Adeyemi' }) });
      const served = (await asked(WANJIRU, 'GET', '/v1/policies')).data ?? [];
      const inOperations = async (email) => {
        people[email] ??= await signIn(browser, consoleUrl, email);
        await people[email].evaluate(() => sessionStorage.setItem('ops-team', 'team_ops'));
      };
      const cards = async (email) => {
        await inOperations(email);
        const seen = await look(email, '/govern/policies');
        const page = people[email];
        await page.getByTestId('policy-cards').waitFor({ timeout: 60_000 });
        const drawn = await page.locator('[data-testid^="setting-policy-"]').evaluateAll((els) => els.map((e) => ({ key: e.getAttribute('data-testid').slice('setting-policy-'.length), off: e.querySelector('fieldset')?.disabled, text: e.textContent })));
        const keys = (off) => drawn.filter((c) => c.off === off).map((c) => c.key);
        return { page, seen, drawn, open: keys(false), locked: keys(true) };
      };
      // Sets memory retention on the page and answers what the service said, or 'off' for a control that is off.
      const setRetention = async (page, days) => {
        const card = page.getByTestId('setting-policy-memoryRetentionDays');
        if (await card.getByRole('spinbutton').isDisabled()) return 'off';
        await card.getByRole('spinbutton').fill(String(days));
        const put = page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/v1/policies/memoryRetentionDays'), { timeout: 30_000 }).catch(() => null);
        await card.getByRole('button', { name: 'Save' }).click();
        return (await put)?.status();
      };

      const admin = await cards(WANJIRU);
      const retention = admin.drawn.find((c) => c.key === 'memoryRetentionDays');
      const adminSaved = await setRetention(admin.page, 90);
      check('10 Policies: a workspace admin may change every policy, memory retention and Re-sign-in included, and saves one', admin.locked.length === 0 && admin.open.includes('stepUp') && adminSaved === 200, { locked: admin.locked, saved: adminSaved });
      check('11 Policies: the card names the workspace role that gives the right', /Changed by .*Security admin/.test(retention?.text ?? ''), retention?.text);

      const teamAdmin = await cards(PRIYA);
      const teamWhy = await locksSayWhy(PRIYA, teamAdmin.seen);
      check('12 Policies: a team admin reads why memory retention and Re-sign-in are locked', ['memoryRetentionDays', 'stepUp'].every((k) => teamAdmin.locked.includes(k)) && teamWhy === true, { locked: teamAdmin.locked, why: teamWhy });

      const security = await cards(SAM);
      const securitySaved = await setRetention(security.page, 60);
      const workspaceWide = served.filter((p) => p.changedBy === 'settings.manage').map((p) => p.key);
      const wrong = security.drawn.filter((c) => workspaceWide.includes(c.key) === c.off).map((c) => c.key);
      const securityWhy = await locksSayWhy(SAM, security.seen);
      const approvals = await look(SAM, '/settings/approvals');
      const ruleLocked = await security.page.getByTestId('setting-approvals-team').getByTestId('setting-lock').count();
      check('13 Policies: a Security admin acting in another team changes the policies of the workspace, and never that team’s own rules', accepted.status === 200 && securitySaved === 200 && wrong.length === 0 && security.locked.length > 0 && securityWhy === true && ruleLocked === 1 && (await locksSayWhy(SAM, approvals)) === true, { joined: accepted.status, saved: securitySaved, wrong, locked: security.locked, why: securityWhy, ruleLocked });

      // 9 With the sample_settings flag off, the pages still on sample data are gone: not in the sidebar, Find or the
      // account menu, and their routes answer not found.
      await sam.goto(`${consoleUrl}/settings/workspace/storage`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('page-header').waitFor({ timeout: 120_000 });
      await sam.waitForTimeout(1_000);
      const links = await sam.locator('a[href]').evaluateAll((as) => as.map((a) => new URL(a.href).pathname));
      const offered = HIDDEN.filter((h) => links.includes(h));
      const findHits = [];
      for (const q of ['usage', 'notifications', 'webhooks', 'gate', 'security', 'wiki']) {
        await sam.getByTestId('settings-find').fill(q);
        await sam.waitForTimeout(300);
        const hrefs = await sam.getByTestId('settings-find-results').locator('a[href]').evaluateAll((as) => as.map((a) => new URL(a.href).pathname)).catch(() => []);
        findHits.push(...hrefs.filter((h) => HIDDEN.includes(h)));
      }
      await sam.getByTestId('settings-find').fill('');
      const notFound = {};
      for (const h of HIDDEN) {
        await sam.goto(`${consoleUrl}${h}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        notFound[h] = await sam.getByText(/could not be found/i).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      }
      check('9 the pages still on sample data are not offered and answer not found', offered.length === 0 && findHits.length === 0 && Object.values(notFound).every(Boolean), { offered, findHits, notFound });

      check('no page errors', (sam.errors ?? []).length === 0, sam.errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: {} },
);

finish();
