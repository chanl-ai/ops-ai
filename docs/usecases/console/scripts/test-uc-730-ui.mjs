// uc-730 a first-time admin decides what happens when an agent changes an app with one switch, ui layer.
// Platform sign-in as Wanjiru Kamau, admin of every team, whose team has saved no approval setting. Govern › Approvals
// shows the team switch, off, and asks who answers only once it is on; the old approval rows and "Requester may decide"
// are no longer on Policies. A reviewer role, once saved, survives a reload. Advanced holds the "Test accounts never ask"
// checkbox, which is on until a team saves it off, and points to the Roles page for who may approve their own requests.
// A tool's own page sets its answer for whoever may change approvals, and offers only what the service would accept.
import { PLATFORM_PORT, TOOLS_PORT, approveToolReview, check, chromium, finish, consoleSignIn, withUiStack } from '@ops-ai/usecase-runner/harness';
import { refund } from '../../lib/step_sheet.mjs';
import { agents, saveAndPublish } from '../../lib/workflow_ui.mjs';

const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const TAG = Math.random().toString(36).slice(2, 6);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const as = async (email, team) => ({ Authorization: `Bearer ${await tokenFor(email)}`, 'X-Team-Id': team, 'Content-Type': 'application/json' });
const json = async (r) => {
  const body = await r.json();
  if (body.data === undefined) throw new Error(`${r.url} answered ${r.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body.data;
};

const SWITCH = /Ask before an agent changes anything in an app/i;
const MAKERS = /Writes an app or template marks/i;
const TEST_ACCOUNTS = /Test accounts never ask/i;
const TEST_RUNS = /Test runs on live accounts ask first/i;

async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
  }
}

await withUiStack(async (consoleUrl, stack) => {
  const browser = await chromium.launch();
  const errors = [];
  try {
    const page = await consoleSignIn(browser, consoleUrl, 'w.kamau@harborpine.example', 'northfield-demo', errors);
    page.setDefaultTimeout(30_000);

    await step('1 Approvals shows the team switch, off, and no question about who answers', async () => {
      await page.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const switches = page.getByRole('switch');
      await switches.first().waitFor();
      const names = await switches.evaluateAll((els) => els.map((e) => e.getAttribute('aria-label') || e.textContent || ''));
      const only = page.getByRole('switch', { name: SWITCH });
      const makers = page.getByRole('switch', { name: MAKERS });
      check('1 the team switch and the makers switch, no other', (await switches.count()) === 2 && (await only.count()) === 1 && (await makers.count()) === 1, names);
      check('1 it is off', (await only.getAttribute('aria-checked')) === 'false');
      check('1 the choice of who answers is not shown while it is off', (await page.getByText(/Ask a reviewer/i).count()) === 0);
    });

    await step('2 Turning it on asks who answers, with the person chosen', async () => {
      await page.getByRole('switch', { name: SWITCH }).click();
      await page.getByText(/Ask a reviewer/i).first().waitFor();
      const person = page.getByRole('radio', { name: /Ask the person/i });
      check('2 Ask the person is chosen first', (await person.isChecked()) === true);
      check('2 no reviewer role is asked while the person answers', (await page.getByRole('combobox', { name: 'Reviewer role' }).count()) === 0);
      await page.getByRole('radio', { name: /Ask a reviewer/i }).click();
      const role = page.getByRole('combobox', { name: 'Reviewer role' });
      await role.first().waitFor().catch(() => {});
      check('2 the reviewer role is asked once a reviewer answers', (await role.count()) === 1);
    });

    await step('3 Advanced holds Test accounts never ask, on until a team saves it off', async () => {
      await page.getByTestId('approvals-advanced').click();
      const box = page.getByRole('checkbox', { name: TEST_ACCOUNTS });
      await box.waitFor();
      check('3 it is on by default', (await box.getAttribute('aria-checked')) === 'true');
      const own = page.getByTestId('approvals-own-requests');
      check('3 who approves their own requests points to the Roles page', (await own.getByRole('link', { name: 'Roles' }).getAttribute('href')) === '/govern/access/roles');
      check('3 the text names the Approvals · Decide cell', /Approvals · Decide/.test(await own.innerText()) && !/Reviews row/.test(await own.innerText()));
      check('3 there is no two-person switch', (await page.getByRole('switch', { name: /two.person/i }).or(page.getByRole('checkbox', { name: /two.person/i })).count()) === 0);
      await box.click();
      await page.getByTestId('setting-approvals-test-accounts').getByRole('button', { name: 'Save' }).click();
      await page.getByText(/Saved/).first().waitFor();
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('approvals-advanced').click();
      const again = page.getByRole('checkbox', { name: TEST_ACCOUNTS });
      await again.waitFor();
      check('3 it stays off after a reload', (await again.getAttribute('aria-checked')) === 'false');
      await again.click();
      await page.getByTestId('setting-approvals-test-accounts').getByRole('button', { name: 'Save' }).click();
      await page.getByText(/Saved/).first().waitFor();
    });

    await step('3b Advanced holds Test runs on live accounts ask first, on until a team saves it off', async () => {
      await page.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('approvals-advanced').click();
      const box = page.getByRole('checkbox', { name: TEST_RUNS });
      await box.waitFor();
      check('3b it is on by default', (await box.getAttribute('aria-checked')) === 'true');
      await box.click();
      await page.getByTestId('setting-approvals-test-runs').getByRole('button', { name: 'Save' }).click();
      await page.getByText(/Saved: Test runs/).first().waitFor();
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('approvals-advanced').click();
      const again = page.getByRole('checkbox', { name: TEST_RUNS });
      await again.waitFor();
      check('3b it stays off after a reload', (await again.getAttribute('aria-checked')) === 'false');
      await again.click();
      await page.getByTestId('setting-approvals-test-runs').getByRole('button', { name: 'Save' }).click();
      await page.getByText(/Saved: Test runs/).first().waitFor();
    });

    await step('4 Policies no longer holds the old approval rows or Requester may decide', async () => {
      const refused = [];
      const watch = (r) => {
        if (r.url().includes('/api/') && r.status() >= 400) refused.push(`${r.status()} ${new URL(r.url()).pathname}`);
      };
      page.on('response', watch);
      await page.goto(`${consoleUrl}/settings/policies`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByText('Private chat threads').first().waitFor();
      await page.waitForLoadState('networkidle');
      page.off('response', watch);
      check('4 the Policies page makes no request that is refused or missing', refused.length === 0, refused);
      const old = await page.getByText(/Approve every tool write|Approve writes of these apps|Apps that change without asking|Requester may decide/i).count();
      check('4 the approval rows moved to Approvals', old === 0, old);
    });

    // Steps 7 and 8 run on the team's defaults (nothing saved), so they come before step 5: it saves the switch on with a
    // reviewer answering, which changes how the card is held.
    let held = null;
    await step('7 A test run of a write on a live account shows the approval card; no refuses it, yes runs it', async () => {
      // A published Operations module with one write, on the fake bank, and no account of its own: a live account.
      const S = await as('s.adeyemi@harborpine.example', 'team_security');
      const J = await as('j.richardson@harborpine.example', 'team_ops');
      const N = await as('n.petrov@harborpine.example', 'team_security');
      await fetch(`${tools}/v1/egress/hosts`, { method: 'POST', headers: S, body: JSON.stringify({ value: stack.bank.host, note: 'uc-730' }) });
      await fetch(`${tools}/v1/egress/ranges`, { method: 'POST', headers: S, body: JSON.stringify({ value: stack.bank.range, note: 'uc-730' }) });
      const id = (await json(await fetch(`${tools}/v1/tool-modules/blank`, { method: 'POST', headers: J, body: JSON.stringify({ displayName: `Holds ${TAG}`, name: `uc730-holds-${TAG}`, type: 'http' }) }))).id;
      const op = `place_hold_${TAG}`;
      await json(await fetch(`${tools}/v1/tool-modules/${id}/operations`, { method: 'POST', headers: J, body: JSON.stringify({ name: op, description: 'Place a hold', access: 'write', method: 'POST', url: `https://${stack.bank.host}/accounts/{account_id}/holds`, headers: [] }) }));
      await json(await fetch(`${tools}/v1/tool-modules/${id}/reviews`, { method: 'POST', headers: J, body: JSON.stringify({ note: 'uc-730' }) }));
      await approveToolReview(id, N, J);
      const james = await consoleSignIn(browser, consoleUrl, 'j.richardson@harborpine.example', 'northfield-demo', errors);
      await james.goto(`${consoleUrl}/tools/${id}/operations/${op}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const panel = james.getByTestId('module-test-panel');
      await panel.waitFor();
      const runs = [];
      james.on('request', (r) => {
        if (r.method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${id}/test`)) runs.push(r.postDataJSON());
      });
      const run = async () => {
        await panel.getByRole('radio', { name: 'Real' }).or(panel.getByRole('button', { name: 'Real' })).first().click();
        await panel.locator('#t-account_id').fill('CHQ-2219');
        const answered = james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${id}/test`), { timeout: 60_000 });
        await panel.getByRole('button', { name: 'Run' }).click();
        return (await answered).json();
      };
      const first = await run();
      held = { id, body: runs[0] };
      check('7 the first run is held for the person, nothing sent', first.data?.denyReason === 'approval_token_missing', first.data);
      const card = panel.getByTestId('ask-first-card');
      await card.waitFor({ timeout: 15_000 }).catch(async (e) => {
        throw new Error(`${e.message.split('\n')[0]} panel: ${(await panel.innerText()).replace(/\s+/g, ' ').slice(0, 600)}`);
      });
      check('7 the approval card shows Allow and Deny', (await card.getByTestId('ask-first-allow').count()) === 1 && (await card.getByTestId('ask-first-deny').count()) === 1);
      await card.getByTestId('ask-first-deny').click();
      await panel.getByText('Denied', { exact: true }).first().waitFor();
      check('7 Deny sent no second run', runs.length === 1, runs.length);
      check('7 the denied card has no buttons left', (await card.getByTestId('ask-first-allow').count()) === 0);
      await panel.getByRole('button', { name: 'Run' }).click();
      await card.getByTestId('ask-first-allow').waitFor();
      const ran = james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${id}/test`) && r.request().postDataJSON()?.confirmed === true, { timeout: 60_000 });
      await card.getByTestId('ask-first-allow').click();
      const yes = (await ran).json();
      const answer = await yes;
      // The fake bank answers this route 401 (no key on a blank module); what matters is that the gateway sent the write.
      check('7 Allow sends the write to the app', answer.data?.decision === 'allow' && answer.data?.stubbed === false && answer.data?.reachedHost === stack.bank.host && answer.data?.request?.method === 'POST', answer.data);
    });

    await step('8 Under the defaults, a tester who may approve their own requests and one who decides nothing are both asked first', async () => {
      if (!held?.body) throw new Error('step 7 made no test run to repeat');
      // Lena is a chat user, who may not run tools; a custom role lets her, and nothing more.
      const W = await as('w.kamau@harborpine.example', 'team_ops');
      const permissions = ['view', 'run'].map((action) => ({ area: 'tools', action, scope: 'all' }));
      const role = await json(await fetch(`${platform}/v1/roles`, { method: 'POST', headers: W, body: JSON.stringify({ name: `Tool tester ${TAG}`, description: 'Runs tools in tests', permissions }) }));
      const gave = await fetch(`${platform}/v1/roles/${role.id}/holders`, { method: 'POST', headers: W, body: JSON.stringify({ kind: 'person', id: 'usr_chat' }) });
      if (gave.status !== 201) throw new Error(`setup: the tester role was not given: ${gave.status} ${(await gave.text()).slice(0, 200)}`);
      const unconfirmed = { ...held.body, confirmed: undefined };
      for (const [who, email] of [['Priya, who holds Approvals · decide', 'p.shah@harborpine.example'], ['Lena, who decides nothing', 'l.brandt@harborpine.example']]) {
        const r = await fetch(`${tools}/v1/tool-modules/${held.id}/test`, { method: 'POST', headers: await as(email, 'team_ops'), body: JSON.stringify(unconfirmed) });
        const out = r.ok ? (await r.json()).data : { status: r.status, body: (await r.text()).slice(0, 300) };
        check(`8 ${who}: the live-account test run waits for their yes, nothing sent`, out?.decision === 'deny' && out?.denyReason === 'approval_token_missing', out);
      }
    });

    // Steps 9 to 14 use the tool of step 7, before step 5 gives the team a reviewer role: an answer must ask for one.
    const LENA = 'l.brandt@harborpine.example';
    const PRIYA = 'p.shah@harborpine.example';
    const JAMES = 'j.richardson@harborpine.example';
    const byApp = async () => (await json(await fetch(`${platform}/v1/policies`, { headers: await as(PRIYA, 'team_ops') }))).find((p) => p.key === 'appChangesByApp')?.value?.team_ops ?? {};
    const toolPage = async (who) => {
      await who.goto(`${consoleUrl}/tools/${held.id}/operations/${held.body.operation}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await who.getByTestId('module-test-panel').waitFor();
    };
    const answerControl = async (who) => {
      await toolPage(who);
      await who.getByTestId('workbench-policy').click();
      const control = who.getByTestId('op-tool-answer').getByRole('combobox').first();
      await control.waitFor();
      return control;
    };
    const savedPolicy = (who) => who.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes('/v1/policies/'));
    let lena = null;
    let priya = null;
    let james = null;

    await step('9 Someone who may change approvals, and not the tool, sets the tool’s answer', async () => {
      // One other answer is saved first: setting the tool's must leave it in place.
      const kept = await fetch(`${platform}/v1/policies/appChangesByApp`, { method: 'PUT', headers: await as(PRIYA, 'team_ops'), body: JSON.stringify({ value: { 'tool:another_tool': { answer: 'person' } } }) });
      if (kept.status !== 200) throw new Error(`setup: the first answer was not saved: ${kept.status} ${(await kept.text()).slice(0, 200)}`);
      // Signed in after the save above: a policy change refuses every token issued before it.
      const W = await as('w.kamau@harborpine.example', 'team_ops');
      const permissions = [['access', 'view'], ['approvals', 'manage']].map(([area, action]) => ({ area, action, scope: 'all' }));
      const role = await json(await fetch(`${platform}/v1/roles`, { method: 'POST', headers: W, body: JSON.stringify({ name: `Approvals keeper ${TAG}`, description: 'Sets who is asked', permissions }) }));
      const gave = await fetch(`${platform}/v1/roles/${role.id}/holders`, { method: 'POST', headers: W, body: JSON.stringify({ kind: 'person', id: 'usr_chat' }) });
      if (gave.status !== 201) throw new Error(`setup: the approvals role was not given: ${gave.status} ${(await gave.text()).slice(0, 200)}`);
      lena = await consoleSignIn(browser, consoleUrl, LENA, 'northfield-demo', errors);
      const control = await answerControl(lena);
      check('9 the tool’s own settings stay locked for her', await lena.locator('#op-access').isDisabled());
      check('9 the answer is hers to set', await control.isEnabled());
      const put = savedPolicy(lena);
      await control.click();
      await lena.getByRole('option', { name: 'Ask the person' }).click();
      const status = (await put).status();
      const now = await byApp();
      check('9 it is saved for this tool, and the other answer is kept', status === 200 && now[`tool:${held.body.operation}`]?.answer === 'person' && now['tool:another_tool']?.answer === 'person', { status, now });
    });

    await step('10 A reviewer’s answer for a tool asks for the role before it is saved', async () => {
      priya = await consoleSignIn(browser, consoleUrl, PRIYA, 'northfield-demo', errors);
      const control = await answerControl(priya);
      const sent = [];
      priya.on('request', (r) => r.method() === 'PUT' && r.url().includes('/v1/policies/') && sent.push(r.postDataJSON()));
      await control.click();
      await priya.getByRole('option', { name: 'Ask a reviewer' }).click();
      const role = priya.getByTestId('op-tool-answer-role');
      await role.waitFor({ timeout: 15_000 }).catch(() => {});
      check('10 the role is asked for, and nothing is saved without it', (await role.count()) === 1 && sent.length === 0, { asked: await role.count(), sent });
      await role.click({ timeout: 10_000 });
      const put = savedPolicy(priya);
      await priya.getByRole('option').first().click();
      const status = (await put).status();
      const entry = (await byApp())[`tool:${held.body.operation}`];
      check('10 the answer is saved with its role', status === 200 && entry?.answer === 'reviewer' && !!entry?.reviewerRole, { status, entry });
    });

    await step('11 By app asks for the reviewer’s role too', async () => {
      await priya.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await priya.getByTestId('approvals-advanced').click();
      await priya.getByTestId('approvals-app-picker').getByRole('button', { name: 'Add app' }).click();
      await priya.getByRole('option').first().click();
      await priya.keyboard.press('Escape');
      const row = priya.locator('[data-testid^="approvals-app-"]:not([data-testid="approvals-app-picker"])').first();
      await row.getByRole('combobox', { name: /^Answer for/ }).click();
      await priya.getByRole('option', { name: 'Ask a reviewer' }).click();
      const role = row.getByRole('combobox', { name: /^Reviewer role for/ });
      await role.waitFor({ timeout: 15_000 }).catch(() => {});
      check('11 the row asks which role reviews', (await role.count()) === 1);
      const sent = [];
      priya.on('request', (r) => r.method() === 'PUT' && r.url().includes('/v1/policies/') && sent.push(r.postDataJSON()));
      await priya.getByTestId('setting-approvals-apps').getByRole('button', { name: 'Save' }).click();
      await row.getByText('Choose the role that reviews.').waitFor({ timeout: 10_000 });
      check('11 Save without a role says so and sends nothing', sent.length === 0, sent);
    });

    await step('12 A test run of a tool a reviewer answers says so, with no Allow that would be refused', async () => {
      const saved = await fetch(`${platform}/v1/policies/appChangesByApp`, { method: 'PUT', headers: await as(PRIYA, 'team_ops'), body: JSON.stringify({ value: { [`tool:${held.body.operation}`]: { answer: 'reviewer', reviewerRole: 'reviewer' } } }) });
      if (saved.status !== 200) throw new Error(`setup: the reviewer answer was not saved: ${saved.status} ${(await saved.text()).slice(0, 200)}`);
      james = await consoleSignIn(browser, consoleUrl, JAMES, 'northfield-demo', errors);
      await toolPage(james);
      const panel = james.getByTestId('module-test-panel');
      await panel.getByRole('radio', { name: 'Real' }).or(panel.getByRole('button', { name: 'Real' })).first().click();
      await panel.locator('#t-account_id').fill('CHQ-2219');
      const answered = james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${held.id}/test`), { timeout: 60_000 });
      await panel.getByRole('button', { name: 'Run' }).click();
      const run = (await (await answered).json()).data;
      const said = panel.getByText('A reviewer answers this tool');
      await said.or(panel.getByTestId('ask-first-card')).first().waitFor();
      check('12 the run is held and the panel names the reviewer, with no Allow', run?.denyReason === 'approval_token_missing' && (await said.count()) === 1 && (await panel.getByTestId('ask-first-allow').count()) === 0, { reason: run?.denyReason, said: await said.count() });
    });

    await step('13 Request approval offers published workflows only: the service refuses one that never was', async () => {
      const J = await as(JAMES, 'team_ops');
      const live = await saveAndPublish(J, { ...refund(`uc730_live_${TAG}`), name: `Published refunds ${TAG}` });
      const draft = await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: { ...refund(`uc730_draft_${TAG}`), name: `Unpublished refunds ${TAG}` } }) });
      if (!live.live || draft.status !== 201) throw new Error(`setup: the two workflows were not made: ${live.answer}, ${draft.status}`);
      await james.goto(`${consoleUrl}/data/tools/${held.id}?tab=access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByRole('button', { name: 'Request approval' }).first().click();
      await james.getByRole('button', { name: 'Choose a workflow' }).click();
      await james.getByPlaceholder('Search workflows').fill(`refunds ${TAG}`);
      await james.getByRole('option', { name: new RegExp(`Published refunds ${TAG}`) }).waitFor();
      const listed = () => james.getByRole('option').allInnerTexts();
      // The rows of the empty search stay until the typed one answers.
      for (let i = 0; i < 20 && !(await listed()).every((o) => o.includes(TAG)); i++) await james.waitForTimeout(500);
      const offered = await listed();
      check('13 Request approval offers the published workflow and not the unpublished one', offered.length === 1 && !offered.some((o) => /Unpublished/.test(o)), offered);
    });

    await step('14 Someone who may only read tools is offered no request and no Logs', async () => {
      await lena.goto(`${consoleUrl}/data/tools/${held.id}?tab=access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await lena.getByText('No workflow is approved').waitFor();
      const requests = await lena.getByRole('button', { name: 'Request approval' }).count();
      await lena.goto(`${consoleUrl}/data/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await lena.getByTestId('tools-tab-custom').waitFor();
      const logs = await lena.getByTestId('tools-tab-logs').count();
      await priya.goto(`${consoleUrl}/data/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const adminLogs = await priya.getByTestId('tools-tab-logs').waitFor().then(() => 1, () => 0);
      check('14 no Request approval and no Logs tab for her; an admin has Logs', requests === 0 && logs === 0 && adminLogs === 1, { requests, logs, adminLogs });
      await fetch(`${platform}/v1/policies/appChangesByApp`, { method: 'PUT', headers: await as(PRIYA, 'team_ops'), body: JSON.stringify({ value: {} }) });
    });

    await step('5 A saved reviewer role survives a reload', async () => {
      await page.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('switch', { name: SWITCH }).click();
      await page.getByRole('radio', { name: /Ask a reviewer/i }).click();
      await page.getByRole('combobox', { name: 'Reviewer role' }).click();
      const option = page.getByRole('option').first();
      const chosen = ((await option.textContent()) ?? '').trim();
      await option.click();
      await page.getByTestId('setting-approvals-team').getByRole('button', { name: 'Save' }).click();
      await page.getByText(/Saved: Ask before/).first().waitFor();
      const answered = page.waitForResponse((r) => r.url().endsWith('/v1/policies') && r.request().method() === 'GET' && r.ok());
      await page.reload({ waitUntil: 'domcontentloaded' });
      const rule = (await (await answered).json()).data.find((p) => p.key === 'appChanges')?.value ?? {};
      const stored = Object.entries(rule).flatMap(([team, v]) => (team !== '*' && v.answer === 'reviewer' && v.reviewerRole ? [v.reviewerRole] : []));
      const role = page.getByRole('combobox', { name: 'Reviewer role' });
      await role.waitFor();
      // The box shows the role's id until its name has been read, so it is read again until the name is there.
      const shownNow = async () => ((await role.textContent()) ?? '').trim();
      let shown = await shownNow();
      for (const end = Date.now() + 30_000; shown !== chosen && Date.now() < end; shown = await shownNow()) await page.waitForTimeout(250);
      check('5 the reviewer role is still chosen after a reload', stored.length === 1 && shown === chosen, { chosen, shown, stored });
    });

        await step('6 A member reads why a setting is locked, from the permission check', async () => {
      const member = await consoleSignIn(browser, consoleUrl, 'r.menon@harborpine.example', 'northfield-demo', errors);
      await member.goto(`${consoleUrl}/settings/approvals`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const lock = member.getByTestId('setting-lock').first();
      await lock.waitFor();
      // The lock shows the permission alone until GET /v1/me/why answers, so read it again once the reason has arrived.
      const reasonOf = async () => ((await lock.textContent()) ?? '').replace(/\s+/g, ' ').trim();
      // The reason is the permission check's own (GET /v1/me/why for approvals.manage), so the page names no role itself.
      const why = await json(await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/me/why?area=approvals&action=manage`, { headers: await as('r.menon@harborpine.example', 'team_ops') }));
      const reason = why.refusedBy?.reason ?? '';
      for (let i = 0; i < 20 && reason && !(await reasonOf()).includes(reason); i++) await member.waitForTimeout(500);
      const text = await reasonOf();
      check('6 the lock gives the reason the permission check gives, and names no role of its own', reason.length > 0 && text.includes(reason) && !/^Only an? /i.test(text), { text, reason });
    });

    check('no page errors', errors.length === 0, errors);
  } finally {
    await browser.close();
  }
}, { platform: true, demo: true });
finish();
