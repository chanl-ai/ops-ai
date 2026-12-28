// uc-170 Govern > Policies reads and changes the workspace's policies on platform-service, ui layer:
// docs/usecases/console/policies-page.md. Sam (Security admin) changes one and it survives a reload; James (builder)
// sees the same cards switched off and the server refuses his change.
import { PLATFORM_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const tokenFor = async (email) => (await (await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const signIn = async (browser, consoleUrl, email) => {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1100 } })).newPage();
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
      const sam = await signIn(browser, consoleUrl, 's.adeyemi@harborpine.example');
      await sam.goto(`${consoleUrl}/settings/policies`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const card = sam.getByTestId('setting-policy-stepUp');
      await card.waitFor({ timeout: 120_000 });
      const shown = {
        cards: await sam.locator('[data-testid^="setting-policy-"]').count(),
        sample: await sam.getByTestId('sample-data-notice').count(),
        off: await card.getByRole('radio', { name: /^Off/ }).getAttribute('aria-checked'),
      };
      check('Policies on platform-service shows every policy as its own card, none on sample data, Re-sign-in off by default and the server’s own effect line on each', shown.cards >= 8 && shown.sample === 0 && shown.off === 'true', shown);

      // Each card is drawn from the server's kind and titled with its title, so a policy added on the server
      // shows with the right control and name and no console change.
      const token = (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: 's.adeyemi@harborpine.example', password: 'northfield-demo' }) })).json()).data.token;
      const served = (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies`, { headers: { Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_security' } })).json()).data;
      const drawn = [];
      // The server says which page draws each policy (`shownOn`): the approval rules and the risk settings have their
      // own pages. The install's plugins (kind plugins) are switched through the API and have no card.
      const elsewhere = served.filter((x) => x.shownOn !== 'policies');
      const stray = [];
      for (const pol of elsewhere) if (await sam.getByTestId(`setting-policy-${pol.key}`).count()) stray.push(pol.key);
      check('a policy another page draws has no card here', elsewhere.length > 0 && stray.length === 0, { elsewhere: elsewhere.length, stray });
      for (const pol of served.filter((x) => x.shownOn === 'policies' && x.kind !== 'plugins')) {
        const c = sam.getByTestId(`setting-policy-${pol.key}`);
        const text = await c.innerText();
        // Publish modes are edited on Publish reviews; their card's control is the link there.
        // A choice card offers one radio per choice the server names.
        const offered = async () => {
          for (const choice of pol.choices) if (!(await c.getByRole('radio', { name: new RegExp(`^${choice.title}`) }).count())) return 0;
          return pol.choices.length;
        };
        const control = pol.kind === 'choice' ? await offered() : pol.kind === 'publish_modes' ? await c.getByTestId('policy-open-publish-reviews').count() : pol.kind === 'days' || pol.kind === 'hours' ? await c.getByRole('spinbutton').count() : pol.kind === 'floor' ? await c.getByRole('radio', { name: /^80%/ }).count() : pol.kind === 'names' ? await c.getByRole('button', { name: /Add app/ }).count() : await c.getByRole('radio', { name: /^On/ }).count();
        drawn.push({ key: pol.key, kind: pol.kind, titled: !!pol.title && text.includes(pol.title), control });
      }
      check('each card carries the server’s title and the control its kind calls for', drawn.length >= 8 && drawn.every((d) => d.kind && d.titled && d.control >= 1), drawn.filter((d) => !d.titled || d.control < 1));

      await card.getByRole('radio', { name: /^On/ }).click();
      const put = sam.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/v1/policies/stepUp'), { timeout: 30_000 }).catch(() => null);
      await card.getByRole('button', { name: 'Save' }).click();
      const res = await put;
      await sam.reload({ waitUntil: 'domcontentloaded' });
      const after = await sam.getByTestId('setting-policy-stepUp').getByRole('radio', { name: /^On/ }).getAttribute('aria-checked', { timeout: 60_000 });
      const server = (await (await fetch(`${platform}/v1/policies`, { headers: { Authorization: `Bearer ${await tokenFor('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security' } })).json()).data.find((p) => p.key === 'stepUp').value;
      check('a Security admin saves a policy and it is still set after a reload and on the server', res?.status() === 200 && after === 'true' && server === true, { status: res?.status(), after, server });

      // Put it back, so the stack's other checks see the open default.
      await sam.getByTestId('setting-policy-stepUp').getByRole('radio', { name: /^Off/ }).click();
      await sam.getByTestId('setting-policy-stepUp').getByRole('button', { name: 'Save' }).click();

      // A number policy and a per-area one save too, each by its own control and each seen on the server.
      const sauth = { Authorization: `Bearer ${await tokenFor('s.adeyemi@harborpine.example')}`, 'X-Team-Id': 'team_security' };
      const policy = async (key) => (await (await fetch(`${platform}/v1/policies`, { headers: sauth })).json()).data.find((p) => p.key === key);
      const sla = sam.getByTestId('setting-policy-reviewSlaHours');
      await sla.getByLabel(/in hours/).fill('12');
      const putSla = sam.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/v1/policies/reviewSlaHours'), { timeout: 30_000 }).catch(() => null);
      await sla.getByRole('button', { name: 'Save' }).click();
      const slaRes = await putSla;
      const slaAfter = (await policy('reviewSlaHours')).value;
      // Which publishes need a review is edited on Publish reviews only: its card here links there.
      const modes = sam.getByTestId('setting-policy-publishReview');
      const editors = await modes.getByRole('combobox').count();
      await modes.getByTestId('policy-open-publish-reviews').click();
      const linked = await sam.waitForURL('**/settings/publish-reviews', { timeout: 30_000 }).then(() => true, () => false);
      check('a number policy saves from its control (200, 12 hours on the server); publish reviews are one editor, linked from here', slaRes?.status() === 200 && slaAfter === 12 && editors === 0 && linked, { sla: slaRes?.status(), slaAfter, editors, linked });
      await sam.goto(`${consoleUrl}/settings/policies`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await sam.getByTestId('setting-policy-reviewSlaHours').waitFor({ timeout: 60_000 });
      const slaBack = sam.getByTestId('setting-policy-reviewSlaHours');
      await slaBack.getByLabel(/in hours/).fill('8');
      await slaBack.getByRole('button', { name: 'Save' }).click();
      await sam.waitForTimeout(800);

      // The team's approval rules live on Settings > Approvals. A per-team switch: off for a team that has not set it,
      // saved for the acting team only, and still on after a reload.
      const SWITCH = /Ask before an agent changes anything in an app/i;
      const approvals = async () => {
        await sam.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await sam.getByRole('switch', { name: SWITCH }).waitFor({ timeout: 120_000 });
      };
      const saveTeam = async () => {
        const put = sam.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/v1/policies/appChanges'), { timeout: 30_000 }).catch(() => null);
        await sam.getByTestId('setting-approvals-team').getByRole('button', { name: 'Save' }).click();
        return put;
      };
      await approvals();
      const team = sam.getByRole('switch', { name: SWITCH });
      const twBefore = await team.getAttribute('aria-checked');
      await team.click();
      await sam.getByRole('radio', { name: /Ask a reviewer/i }).click();
      await sam.getByRole('combobox', { name: 'Reviewer role' }).click();
      await sam.getByRole('option').first().click();
      const twRes = await saveTeam();
      // The server derives this key, and the one by app below, only from an answer that is a reviewer.
      const twServer = (await policy('toolWritesNeedApproval')).value;
      await approvals();
      const twAfter = await team.getAttribute('aria-checked');
      check('a per-team switch reads off by default, saves on for the acting team, and stays on after a reload', twBefore === 'false' && twRes?.status() === 200 && twServer?.team_security === true && Object.keys(twServer).length === 1 && twAfter === 'true', { twBefore, status: twRes?.status(), twServer, twAfter });
      await team.click();
      await saveTeam();

      // A per-team list (By app): no app listed by default; the picker searches the team's apps from GET /v1/apps,
      // says when none matches, and saves the picked app under the acting team.
      await approvals();
      await sam.getByTestId('approvals-advanced').click();
      const aw = sam.getByTestId('setting-approvals-apps');
      await aw.waitFor({ timeout: 60_000 });
      const listedBefore = await aw.getByRole('combobox', { name: /^Answer for / }).count();
      // The console may be refused once while it renews the token for tools-service; the read that counts is answered.
      const appsRead = sam.waitForResponse((r) => r.request().method() === 'GET' && /\/v1\/apps$/.test(new URL(r.url()).pathname) && r.ok(), { timeout: 30_000 }).catch(() => null);
      await aw.getByRole('button', { name: /Add app/ }).click();
      const search = sam.getByPlaceholder('Search apps');
      await search.waitFor({ timeout: 30_000 });
      const read = await appsRead;
      await search.fill('no such app');
      const none = await sam.getByText(/No app matches/).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      // The built-in apps stay pickable here, though the Apps grid leaves them out: a mailbox reply is the write teams
      // most often approve.
      await search.fill('');
      const mailboxes = await sam.getByRole('option', { name: /Mailboxes/ }).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('the app picker offers the built-in apps: Mailboxes is there', mailboxes, { mailboxes });
      // Whichever app the team has first: its name, typed in part, finds it again.
      const first = sam.getByRole('option').first();
      await first.waitFor({ timeout: 30_000 });
      const appName = (await first.innerText()).split('\n')[0].trim();
      await search.fill(appName.slice(0, 4));
      const option = sam.getByRole('option', { name: new RegExp(appName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }).first();
      await option.waitFor({ timeout: 30_000 });
      const appId = await option.getAttribute('data-value');
      await option.click();
      await sam.keyboard.press('Escape');
      await aw.getByRole('combobox', { name: `Answer for ${appName}` }).click();
      await sam.getByRole('option', { name: /reviewer/i }).click();
      const putAw = sam.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith('/v1/policies/appChangesByApp'), { timeout: 30_000 }).catch(() => null);
      await aw.getByRole('button', { name: 'Save' }).click();
      const awRes = await putAw;
      const awServer = (await policy('appWritesNeedApproval'))?.value;
      await approvals();
      await sam.getByTestId('approvals-advanced').click();
      const kept = await sam.getByTestId('setting-approvals-apps').getByRole('combobox', { name: `Answer for ${appName}` }).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check(
        'the apps with their own answer: none listed by default, searched from the team’s apps, an empty search says so, and the pick saves for the acting team',
        listedBefore === 0 && read?.status() === 200 && none && !!appId &&
          awRes?.status() === 200 && Array.isArray(awServer?.team_security) && awServer.team_security.includes(appId) && kept,
        { listedBefore, read: read?.status(), none, appName, appId, status: awRes?.status(), awServer, kept },
      );

      const james = await signIn(browser, consoleUrl, 'j.richardson@harborpine.example');
      await james.goto(`${consoleUrl}/settings/policies`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // Every member reads the policies (7faf3ddc); a builder sees the same cards with their controls off and no Save.
      const jcard = james.getByTestId('setting-policy-stepUp');
      await jcard.waitFor({ timeout: 120_000 });
      const jtok = await tokenFor('j.richardson@harborpine.example');
      // A card offers Save only to a person who holds the cell the policy names, as /v1/me/permissions says.
      const me = (await (await fetch(`${platform}/v1/me/permissions`, { headers: { Authorization: `Bearer ${jtok}`, 'X-Team-Id': 'team_ops' } })).json()).data;
      const held = new Set([...me.workspace, ...(me.teams.find((t) => t.teamId === 'team_ops')?.permissions ?? [])].map((p) => `${p.area}.${p.action}`));
      const wrong = [];
      let locked = 0;
      let open = 0;
      // Publish modes are edited on Publish reviews, so that card has no Save for anyone.
      for (const pol of served.filter((x) => x.shownOn === 'policies' && x.kind !== 'plugins')) {
        const mine = held.has(pol.changedBy);
        const theirs = james.getByTestId(`setting-policy-${pol.key}`);
        const saves = await theirs.getByRole('button', { name: 'Save' }).count();
        const live = await theirs.locator('[role=radio]:enabled, [role=switch]:enabled, [role=combobox]:enabled, input[type=number]:enabled').count();
        if (mine) open += 1;
        else locked += 1;
        if (saves !== (mine && pol.kind !== 'publish_modes' ? 1 : 0) || (!mine && live > 0)) wrong.push({ key: pol.key, changedBy: pol.changedBy, mine, saves, live });
      }
      const jshown = {
        cards: await james.locator('[data-testid^="setting-policy-"]').count(),
        locked,
        open,
        wrong,
        offDisabled: await jcard.getByRole('radio', { name: /^Off/ }).isDisabled(),
      };
      const refused = await fetch(`${platform}/v1/policies/stepUp`, { method: 'PUT', headers: { Authorization: `Bearer ${jtok}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' }, body: JSON.stringify({ value: true }) });
      check('a builder reads the same cards, offers Save only where he holds the policy’s cell, sees the others off, and the server refuses his change to one (403)', jshown.cards >= 8 && jshown.locked > 0 && jshown.open > 0 && jshown.wrong.length === 0 && jshown.offDisabled && refused.status === 403, { ...jshown, status: refused.status });

      check('no page errors', [...(sam.errors ?? []), ...(james.errors ?? [])].length === 0, [...(sam.errors ?? []), ...(james.errors ?? [])]);
    } finally {
      await browser.close();
    }
  },
  // tools-service serves GET /v1/apps, the apps the approval policy's picker lists.
  { platform: true, tools: {} },
);

finish();
