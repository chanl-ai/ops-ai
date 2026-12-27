// uc-086 a builder takes a bank API from import to a governed agent call, ui layer: docs/usecases/agents/an-agent-with-three-tools.md.
// Signed in through platform-service as the seeded people. tools-service reaches the core-banking fake on https, which
// checks a header key on most routes and a query key on its statement route; the agents service (scripted model, no
// provider) takes its tools from tools-service. Each step is checked on its own, so one failing step still lets the
// later ones report.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, finish, required, shootBothWidths, videoToGif, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';
import { PEOPLE, allowBank, authHeaders, securityAdminOn, setWriteApprovals, setup, signInAs } from '@ops-ai/usecase-runner/steps';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { grantTools, openHeldChatWrite } from '../../lib/workflow_ui.mjs';
import { removeStaleTools } from '../../lib/tools_picker.mjs';

const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const AGENT = 'ag_branch';
const ACCOUNT = 'CHQ-2219';
// The fake bank's key (FAKE_BANK_KEY's default); both secrets hold it, so a wrong or missing one is refused with 401.
const BANK_KEY = 'dev-bank-key';
const JAMES = 'j.richardson@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
// Egress and secrets are changed only by an admin of the Security team.
const SAM = 's.adeyemi@harborpine.example';
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const headers = (email, team = 'team_ops') => authHeaders(email, { team });
const get = async (path, email = JAMES) => setup(await fetch(`${tools}${path}`, { headers: await headers(email) }));

/** Runs one step; a throw fails that step's check with the error and leaves the next steps to run. */
async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 300));
    return undefined;
  }
}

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

async function chat(page, consoleUrl, text) {
  await page.goto(`${consoleUrl}/chat?agent=${AGENT}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const box = page.getByLabel('Message');
  await box.waitFor({ timeout: 120_000 });
  await box.fill(text);
  const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }));
  await page.locator('button[aria-label="Send"]').click();
  const res = await sent;
  // The reply streams; wait for its end, but never past 60 s, so a stream that stays open cannot hang the run.
  await replyDone(res, 60_000);
  return res;
}

/** Runs one operation from its workbench's test panel against the test environment; the response and what was
 * sent. */
async function tryOperation(page, consoleUrl, moduleId, op, fields) {
  await page.goto(`${consoleUrl}/tools/${moduleId}/operations/${op}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const panel = page.getByTestId('module-test-panel');
  await panel.waitFor({ timeout: 120_000 });
  await panel.getByRole('radio', { name: 'Real' }).or(panel.getByRole('button', { name: 'Real' })).first().click();
  for (const [k, v] of Object.entries(fields)) await panel.locator(`#t-${k}`).fill(v);
  const ran = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/test`), { timeout: 60_000 }));
  await panel.getByRole('button', { name: 'Run' }).click();
  const res = await ran;
  const text = res ? await res.text() : '';
  return { status: res?.status(), sent: JSON.parse(res?.request().postData() ?? '{}'), data: required({ status: res?.status() ?? 0, data: text ? JSON.parse(text).data : undefined, text }, `test run of ${op}`) };
}

/** The bank's own record of the account, read through the gateway as the test call does. */
async function holdsOn(moduleId, contextId) {
  const res = await fetch(`${tools}/v1/tool-modules/${moduleId}/test`, { method: 'POST', headers: await headers(JAMES), body: JSON.stringify({ operation: 'get_account', contextId, target: 'sandbox', input: { account_id: ACCOUNT } }) });
  const out = (await setup(res, 'the bank record read')).output;
  return Array.isArray(out?.holds) ? out.holds : undefined;
}


await withUiStack(
  async (consoleUrl, stack) => {
    const browser = await chromium.launch();
    // Team-wide policies are changed by a Security admin who acts in the team (Priya invites Sam to team_ops).
    const samInOps = await securityAdminOn(await signInAs(PEOPLE.priya));
    const errors = [];
    let moduleId;
    let ownerContext;
    let thread;

    // 1. The Security admin allows the bank's host and the private range it serves on.
    await step('1 Sam allows the bank host and range', async () => {
      await allowBank(await signInAs(SAM, { team: 'team_security' }), stack.bank, 'uc-086');
      check('1 Sam allows the bank host and range', true);
    });

    // Approvals are off by default (2026-11-01): steps 9-11 prove a held chat write, so the team turns tool write
    // approvals on before anyone signs in. A policy change raises the workspace's permission version, and a session
    // that began before it gets 401 permissions_changed on its next requests.
    await setWriteApprovals(samInOps, true);
    const james = await signIn(browser, consoleUrl, JAMES, errors);

    // 2. The bank's two keys go in as secrets; no response, list or page shows a value again.
    // A secret belongs to the team that uses it, and that team's builders add it: James, for Operations.
    await step('2 James adds the bank keys as Operations secrets in Settings', async () => {
      const builder = await signIn(browser, consoleUrl, JAMES, errors);
      const made = [];
      for (const name of ['BANK_API_KEY', 'STATEMENTS_API_KEY']) {
        await builder.goto(`${consoleUrl}/settings/secrets`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        // The page header and the empty list both offer Add secret; either opens the same dialog.
        await builder.getByRole('button', { name: 'Add secret' }).first().click({ timeout: 120_000 });
        const dialog = builder.getByRole('dialog', { name: 'Add a secret' });
        await dialog.locator('#secret-name').fill(name);
        await dialog.locator('#secret-value').fill(BANK_KEY);
        const saved = armed(builder.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/secrets'), { timeout: 60_000 }));
        await dialog.getByTestId('secret-submit').click();
        const res = await saved;
        made.push({ name, status: res?.status(), leaked: (await res?.text())?.includes(BANK_KEY) });
      }
      await builder.getByText('STATEMENTS_API_KEY').first().waitFor({ timeout: 30_000 });
      const page = await builder.locator('main').innerText();
      check('2 James adds the bank keys as Operations secrets in Settings', made.every((m) => m.status === 201 && !m.leaked) && !page.includes(BANK_KEY), made);
    });

    // 3. Import: reads preselected, the write opt-in, the statement left for a later version; each operation
    // carries the reference its security scheme names, the header key or the query key.
    await step('3 James imports the bank spec and saves the draft', async () => {
      await james.goto(`${consoleUrl}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByTestId('import-operations').click({ timeout: 120_000 });
      const dialog = james.getByRole('dialog', { name: 'Import operations' });
      await dialog.waitFor({ timeout: 30_000 });
      await dialog.getByText('OpenAPI', { exact: false }).first().click();
      await dialog.locator('#spec-url').fill(`https://${stack.bank.host}/openapi.json`);
      await dialog.getByRole('button', { name: 'Next' }).click();
      await dialog.getByLabel('Access for get_account').waitFor({ timeout: 60_000 });
      await dialog.locator('#op-place_hold').click();
      await dialog.locator('#op-get_statement').click();
      const saved = armed(james.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/tool-modules$/.test(r.url()), { timeout: 60_000 }));
      await dialog.getByRole('button', { name: 'Save draft' }).click();
      const res = await saved;
      const made = res?.ok() ? (await res.json()).data : null;
      moduleId = made?.id;
      const ops = Object.fromEntries((made?.operations ?? []).map((o) => [o.name, o]));
      check(
        '3 James imports the bank spec and saves the draft',
        res?.status() === 201 && ops.get_account?.access === 'read' && ops.place_hold?.access === 'write' && !ops.get_statement,
        { status: res?.status(), module: moduleId, access: Object.fromEntries(Object.entries(ops).map(([k, o]) => [k, o.access])) },
      );
    });

    // 4. Security review: James requests it on the module page; Nadia follows its link to Human Tasks, where
    // every review is decided, and approves it there; it publishes.
    await step('4 Nadia approves the review in Human Tasks and it publishes', async () => {
      await james.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByTestId('header-request-review').click({ timeout: 120_000 });
      const asked = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/reviews`), { timeout: 60_000 }));
      await james.getByRole('dialog', { name: 'Request a security review' }).getByRole('button', { name: 'Request review' }).click();
      const requested = await asked;
      const nadia = await signIn(browser, consoleUrl, NADIA, errors);
      // Nadia reviews from her own team, where James's module page reads as not found; the task opens from Human Tasks.
      const waiting = (await get(`/v1/tool-modules/${moduleId}`)).versions.find((v) => v.status === 'in_review');
      await nadia.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(waiting?.reviewId ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // Before deciding, the review shows what it approves: its operations, the host they reach, and a link
      // to the module itself.
      const panel = nadia.getByTestId('tool-module-review');
      await panel.waitFor({ timeout: 120_000 });
      const operations = await panel.getByTestId('review-operations').innerText().catch(() => '');
      const hosts = await panel.getByTestId('review-hosts').innerText().catch(() => '');
      const link = await panel.getByTestId('review-module-link').getAttribute('href').catch(() => null);
      check(
        '4a the review lists its operations and new host and links to the module',
        /Added/.test(operations) && hosts.includes(stack.bank.host) && link === `/data/tools/${moduleId}`,
        { operations: operations.slice(0, 300), hosts, link },
      );
      const decided = armed(nadia.waitForResponse((r) => r.request().method() === 'POST' && /\/reviews\/[^/]+\/decision$/.test(r.url()), { timeout: 60_000 }));
      await nadia.getByRole('button', { name: 'Approve and publish' }).click({ timeout: 120_000 });
      const res = await decided;
      const body = await get(`/v1/tool-modules/${moduleId}`);
      check('4 Nadia approves the review in Human Tasks and it publishes', requested?.status() === 200 && res?.status() === 200 && body?.status === 'published', { request: requested?.status(), decide: res?.status(), status: body?.status });
    });

    // 5. A new operation, imported into the published module, is a major version: James publishes it, Nadia approves
    // it in Human Tasks, and only then is it served.
    await step('5 James imports get_statement, publishes a version and Nadia approves it', async () => {
      await james.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByTestId('ops-import').click({ timeout: 120_000 });
      const dialog = james.getByRole('dialog', { name: /^Import operations into/ });
      await dialog.getByText('OpenAPI', { exact: false }).first().click();
      await dialog.locator('#spec-url').fill(`https://${stack.bank.host}/openapi.json`);
      await dialog.getByRole('button', { name: 'Next' }).click();
      await dialog.getByLabel('Access for get_statement').waitFor({ timeout: 60_000 });
      // Operations the module already has are listed as in it, never selected or counted; the new read
      // starts selected.
      const inModule = await dialog.getByTestId('op-in-module-get_account').getByText('Already here').count();
      const ownTicked = await dialog.locator('#op-get_account').getAttribute('data-state');
      const ticked = await dialog.locator('#op-get_statement').getAttribute('data-state');
      check('5a the module\'s own operations show as in it and are not selected', inModule === 1 && ownTicked !== 'checked' && ticked === 'checked', { inModule, ownTicked, ticked });
      if (ticked !== 'checked') await dialog.locator('#op-get_statement').click();
      const imported = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/operations/import`), { timeout: 60_000 }));
      await dialog.getByTestId('import-save').click();
      const imp = await imported;
      await james.getByRole('button', { name: 'Publish version' }).click({ timeout: 60_000 });
      const confirm = james.getByRole('dialog', { name: /^Publish a (minor|major) version\?/ });
      await confirm.waitFor({ timeout: 30_000 });
      const promised = /major/.test((await confirm.getByRole('heading').first().innerText().catch(() => '')) || '') ? 'major' : 'minor';
      await confirm.locator('#pub-note').fill('Statements from the legacy statements service');
      const published = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/versions`), { timeout: 60_000 }));
      await confirm.getByRole('button', { name: 'Publish' }).click();
      const pub = await published;
      const version = pub ? (await pub.json()).data : undefined;
      const nadia = await signIn(browser, consoleUrl, NADIA, errors);
      // Nadia reviews from her own team, where James's module page reads as not found; the task opens from Human Tasks.
      const waiting = (await get(`/v1/tool-modules/${moduleId}`)).versions.find((v) => v.status === 'in_review');
      await nadia.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(waiting?.reviewId ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const decided = armed(nadia.waitForResponse((r) => r.request().method() === 'POST' && /\/reviews\/[^/]+\/decision$/.test(r.url()), { timeout: 60_000 }));
      await nadia.getByRole('button', { name: 'Approve and publish' }).click({ timeout: 120_000 });
      const approved = await decided;
      await james.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByRole('tab', { name: /^Versions/ }).click({ timeout: 60_000 });
      const listed = await james.getByText('Statements from the legacy statements service').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const detail = await get(`/v1/tool-modules/${moduleId}`);
      const statement = detail?.operations?.find((o) => o.name === 'get_statement');
      const v2 = (detail?.versions ?? []).find((v) => v.version === '2.0.0');
      // A new operation is reviewed by Security (publish makes it major); the dialog must say so before James publishes.
      check('5b the publish dialog names the version kind publish makes', promised === 'major' && version?.version === '2.0.0', { dialog: promised, made: version?.version });
      check(
        '5 James imports get_statement, publishes a version and Nadia approves it',
        imp?.status() === 200 && pub?.status() === 200 && approved?.status() === 200 && listed && v2?.status === 'published' && statement && !statement.input.some((f) => f.name === 'api_key'),
        { import: imp?.status(), publish: pub?.status(), version: version?.version, approve: approved?.status(), listed, versions: (detail?.versions ?? []).map((v) => `${v.version} ${v.status}`), statementInputs: statement?.input?.map((f) => f.name) },
      );
    });

    // 6. The maintainers tries the reads against the bank with no workflow approval: the header key and the query key are
    // both resolved at call time, and the key the statement route repeats back comes out scrubbed.
    await step('6 James runs get_account and get_statement against the bank from the test panel', async () => {
      const account = await tryOperation(james, consoleUrl, moduleId, 'get_account', { account_id: ACCOUNT });
      ownerContext = account.sent.contextId;
      const statement = await tryOperation(james, consoleUrl, moduleId, 'get_statement', { account_id: ACCOUNT });
      const url = String(statement.data.output?.requestedUrl ?? '');
      check(
        '6 James runs get_account and get_statement against the bank from the test panel',
        account.status === 200 && account.data.stubbed === false && account.data.output?.id === ACCOUNT && statement.status === 200 && statement.data.output?.period === '2026-09' && url.includes('api_key=[secret]') && !JSON.stringify(statement.data).includes(BANK_KEY),
        { account: { status: account.status, stubbed: account.data.stubbed, id: account.data.output?.id, error: account.data.output?.error }, statement: { status: statement.status, url, error: statement.data.output?.error } },
      );
    });

    // 7. Grant the three operations to Branch Concierge, save the draft and publish it.
    await step('7 James grants the operations to Branch Concierge and publishes it', async () => {
      await james.goto(`${consoleUrl}/build/agents/${AGENT}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      // Tools are granted on the agent's Tools tab; the page saves each edit into its draft by itself; the save after the last grant holds every tool.
      const patched = armed(james.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${AGENT}/spec` && ['get_account', 'get_statement', 'place_hold'].every((op) => (r.request().postData() ?? '').includes(`"${op}"`)), { timeout: 60_000 }));
      // The demo agent holds two tools this stack's directory does not offer; a publish is refused while it does.
      // The page reads the agent again after each save. That read is held back here, so a removal that does not wait
      // for its row to go presses the same Remove twice, and the second press saves nothing.
      const agentRead = (url) => url.pathname === `/v1/agents/${AGENT}`;
      await james.route(agentRead, (route) => (route.request().method() === 'GET' ? setTimeout(() => route.continue().catch(() => undefined), 2_000) : route.continue()));
      await removeStaleTools(james);
      await james.unroute(agentRead);
      await grantTools(james, ['get_account', 'get_statement', 'place_hold'], JAMES);
      const patchRes = await patched;
      const saved = patchRes ? (await patchRes.json()).data : undefined;
      await james.getByTestId('request-agent-publish').click({ timeout: 60_000 });
      const publish = james.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
      await publish.getByLabel('What changed').fill('Core banking operations');
      const requested = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${AGENT}/publish-requests`), { timeout: 60_000 }));
      await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
      const pubRes = await requested;
      const review = pubRes ? (await pubRes.json()).data : undefined;
      const held = saved?.spec?.toolIds ?? saved?.toolIds ?? [];
      check('7 James grants the operations to Branch Concierge and publishes it', patchRes?.status() === 200 && ['get_account', 'get_statement', 'place_hold'].every((t) => held.includes(t)) && pubRes?.status() === 201 && review?.status === 'approved', { patch: patchRes?.status(), toolIds: held, publish: pubRes?.status(), review: review?.status });
    });

    // 8. A chat read runs through the gateway on the agent's grant.
    await step('8 a chat read runs get_account through the gateway', async () => {
      await chat(james, consoleUrl, `call get_account {"account_id": "${ACCOUNT}"}`);
      const replied = await james.getByText('Here is what I found.').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const calls = ((await get(`/v1/tool-modules/${moduleId}/activity`))?.recent ?? []).filter((c) => c.target === 'get_account' && c.status === 'ok' && c.actor?.kind === 'agent');
      check('8 a chat read runs get_account through the gateway', replied && calls.length === 1, { replied, agentCalls: calls.length });
    });

    // 9. A chat write waits for an approval and sends nothing.
    let before;
    await step('9 a chat write holds for approval and reaches nothing', async () => {
      before = await holdsOn(moduleId, ownerContext);
      await chat(james, consoleUrl, `call place_hold {"account_id": "${ACCOUNT}", "amount": 25, "reason": "uc-086 suspected fraud"}`);
      thread = /\/chat\/([^/?#]+)/.exec(james.url())?.[1];
      // The card waits on a decision. Approving a request of one's own is a permission someone must tick (ops_platform/roles.py),
      // so James, whose chat drafted the write, is offered no Approve and is told who decides; Maya decides it in step 10.
      // The line and the buttons come from the same card, so the line being drawn is the moment to count the buttons.
      const waitingOn = james.getByTestId('approval-waiting-on').last();
      const card = await waitingOn.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const decider = card ? ((await waitingOn.innerText()).match(/^Waiting on (\S.*)$/)?.[1] ?? null) : null;
      const selfApprove = await james.getByRole('button', { name: /^Approve/ }).count();
      const sent = ((await get(`/v1/tool-modules/${moduleId}/activity`))?.recent ?? []).filter((c) => c.target === 'place_hold');
      const after = await holdsOn(moduleId, ownerContext);
      check('9 a chat write holds for approval and reaches nothing', card && !!decider && selfApprove === 0 && sent.length === 0 && before !== undefined && after?.length === before.length, { card, decider, selfApprove, calls: sent.length, holdsBefore: before?.length, holdsAfter: after?.length, thread });
    });

    // 10. An approver on the module's team decides it in Reviews; the write reaches the bank once.
    await step('10 Maya approves the held write in Reviews and the bank holds it once', async () => {
      const maya = await signIn(browser, consoleUrl, MAYA, errors);
      await openHeldChatWrite(maya, consoleUrl, thread);
      const decided = armed(maya.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 60_000 }));
      // In Human Tasks Approve sits in the task's pinned bar, outside the decision form.
      await maya.getByTestId('review-approve').click();
      const res = await decided;
      // The approval resumes the conversation, which then makes the call; give it a moment to land.
      let ran = [];
      for (let i = 0; i < 15 && ran.length === 0; i++) {
        ran = ((await get(`/v1/tool-modules/${moduleId}/activity`))?.recent ?? []).filter((c) => c.target === 'place_hold' && c.status === 'ok');
        if (ran.length === 0) await new Promise((r) => setTimeout(r, 2_000));
      }
      const after = await holdsOn(moduleId, ownerContext);
      const added = (after ?? []).filter((h) => !(before ?? []).some((b) => b.id === h.id));
      const refused = ((await get(`/v1/tool-modules/${moduleId}/activity`))?.recent ?? []).filter((c) => c.target === 'place_hold' && c.status === 'denied');
      check(
        '10 Maya approves the held write in Reviews and the bank holds it once',
        res?.status() === 200 && ran.length === 1 && added.length === 1 && added[0].amount === 25,
        { decision: res?.status(), runs: ran.length, holdsAdded: added, refused: refused.map((c) => c.denyReason) },
      );
    });

    // 11. The module's call log names who asked, who approved and how each call ended.
    await step('11 the Activity tab shows actor, decision and outcome for each call', async () => {
      await james.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const loaded = armed(james.waitForResponse((r) => r.request().method() === 'GET' && r.url().endsWith(`/v1/tool-modules/${moduleId}/activity`), { timeout: 60_000 }));
      await james.getByRole('tab', { name: /^Activity/ }).click({ timeout: 60_000 });
      const res = await loaded;
      const recent = res ? ((await res.json()).data?.recent ?? []) : [];
      const write = recent.find((c) => c.target === 'place_hold' && c.status === 'ok');
      const writeRow = james.getByTestId(`execution-row-${write?.id}`);
      await writeRow.waitFor({ timeout: 30_000 });
      const text = await writeRow.innerText();
      const runLink = await writeRow.getByRole('link').first().getAttribute('href').catch(() => null);
      check(
        '11 the Activity tab shows actor, decision and outcome for each call',
        // The person who asked is not on the row yet: the caller is the verified agents service until the runner signs
        // a run context naming the user (the data gateway's run context, planned).
        !!write && text.includes(MAYA) && /via ag_branch/.test(text) && /Succeeded/.test(text) && runLink === `/chat/${thread}`,
        { row: text.replace(/\s+/g, ' ').slice(0, 300), runLink, thread, approval: write?.approval, subject: write?.subject, actor: write?.actor },
      );
    });

    // Media for the page: a clip of James's agent list, the agent and the module's call log, and the agent list at both widths.
    await step('media the agent list, the agent and the call log', async () => {
      const videos = mkdtempSync(join(tmpdir(), 'uc-086-video-'));
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, recordVideo: { dir: videos, size: { width: 1440, height: 900 } } });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(`media: ${e.message}`));
      const recording = Date.now();
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      const started = Date.now();
      await page.goto(`${consoleUrl}/build/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByText('Branch Concierge').first().waitFor({ timeout: 60_000 });
      await page.waitForTimeout(1200);
      await page.goto(`${consoleUrl}/build/agents/${AGENT}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('agent-tools-rows').waitFor({ timeout: 60_000 });
      await page.waitForTimeout(1500);
      await page.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('tab', { name: /^Activity/ }).click({ timeout: 60_000 });
      await page.waitForTimeout(1500);
      const clipMs = Date.now() - started;
      const state = await context.storageState();
      await context.close();
      videoToGif(videos, 'agents', 'uc-086-agent-with-three-tools', started - recording, clipMs);
      rmSync(videos, { recursive: true, force: true });
      const still = await browser.newContext({ viewport: { width: 1440, height: 1000 }, storageState: state });
      const shots = await still.newPage();
      await shootBothWidths(shots, 'agents', 'uc-086-agents', async () => {
        await shots.goto(`${consoleUrl}/build/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await shots.getByText('Branch Concierge').first().waitFor({ timeout: 60_000 });
      });
      await still.close();
    });

    // 12. No page error anywhere, and the key never reached a page.
    await step('12 no page errors and no key on any page', async () => {
      check('12 no page errors and no key on any page', errors.length === 0 && !(await james.content()).includes(BANK_KEY), errors);
    });
    await browser.close();
  },
  { platform: true, tools: { bank: 'core', gateway: true } },
);

finish();
