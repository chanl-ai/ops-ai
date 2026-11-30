// uc-055 a bank API goes from import to a governed agent call, ui layer: docs/usecases/console/tool-lifecycle-end-to-end.md.
// Signed in through platform-service as the seeded people; tools-service reads the fake bank over https, and the agents
// service (scripted model, no provider) takes its tools from tools-service. Each step is checked on its own, so one
// failing step still lets the later ones report.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, approveToolReview, check, chromium, finish, required, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';
import { PEOPLE, allowBank, authHeaders, securityAdminOn, setTestRunsDoNotAsk, setWriteApprovals, setup, signInAs } from '@ops-ai/usecase-runner/steps';
import { grantTools, openHeldChatWrite } from '../../lib/workflow_ui.mjs';
import { removeStaleTools } from '../../lib/tools_picker.mjs';

const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const AGENT = 'ag_branch';
const JAMES = 'j.richardson@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
// Egress is changed only by an admin of the Security team.
const SAM = 's.adeyemi@harborpine.example';
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const headers = (email, team = 'team_ops') => authHeaders(email, { team });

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
  // The composer's Send is the one labelled Send; a message's own actions can carry the same text.
  await page.locator('button[aria-label="Send"]').click();
  const res = await sent;
  // The reply streams; wait for its end, but never past 60 s, so a stream that stays open cannot hang the run.
  await replyDone(res, 60_000);
  return res;
}


/** The team's two-person rule (requesterMayDecide off), as an admin sets it on the approvals page. */
async function twoPersonRule(admin, on) {
  await admin.raw.platform.policies_set_policy({ path: { key: 'requesterMayDecide' }, body: { value: !on } });
}

await withUiStack(
  async (consoleUrl, stack) => {
    const browser = await chromium.launch();
    // Team-wide policies are changed by a Security admin who acts in the team (Priya invites Sam to team_ops).
    const samInOps = await securityAdminOn(await signInAs(PEOPLE.priya));
    const errors = [];
    let moduleId;
    try {
      // 1. The Security admin allows the bank's host and the private range it serves on.
      await step('1 Sam allows the bank host and range', async () => {
        const security = await signInAs(SAM, { team: 'team_security' });
        await allowBank(security, stack.bank, 'uc-055');
        // A test run of a live write asks the person unless the team turns testRunsAsk off (the approvals page); step 5 is the owner's own run of the write, so they are off until step 6.
        await setTestRunsDoNotAsk(samInOps);
        check('1 Sam allows the bank host and range', true);
      });

      const james = await signIn(browser, consoleUrl, JAMES, errors);

      // 2. Import: GET as Read and selected, POST as Write and opt-in; the write's stub is the spec's example.
      await step('2 James imports the open spec and saves the draft', async () => {
        await james.goto(`${consoleUrl}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await james.getByTestId('import-operations').click({ timeout: 120_000 });
        const dialog = james.getByRole('dialog', { name: 'Import operations' });
        await dialog.waitFor({ timeout: 30_000 });
        await dialog.getByText('OpenAPI', { exact: false }).first().click();
        await dialog.locator('#spec-url').fill(`https://${stack.bank.host}/v1/openapi-open.json`);
        await dialog.getByRole('button', { name: 'Next' }).click();
        await dialog.getByLabel('Access for get_account').waitFor({ timeout: 60_000 });
        await dialog.locator('#op-place_hold').click();
        const saved = armed(james.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/tool-modules$/.test(r.url()), { timeout: 60_000 }));
        await dialog.getByRole('button', { name: 'Save draft' }).click();
        const res = await saved;
        const made = res?.ok() ? (await res.json()).data : null;
        moduleId = made?.id;
        const ops = Object.fromEntries((made?.operations ?? []).map((o) => [o.name, o]));
        check('2 James imports the open spec and saves the draft', res?.status() === 201 && ops.get_account?.access === 'read' && ops.place_hold?.access === 'write', { status: res?.status(), access: Object.fromEntries(Object.entries(ops).map(([k, o]) => [k, o.access])) });
      });

      // 3. The maintainers requests a security review from the module page.
      await step('3 James requests a security review', async () => {
        await james.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await james.getByTestId('header-request-review').click({ timeout: 120_000 });
        const asked = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/reviews`), { timeout: 60_000 }));
        await james.getByRole('dialog', { name: 'Request a security review' }).getByRole('button', { name: 'Request review' }).click();
        const res = await asked;
        check('3 James requests a security review', res?.status() === 200 && (await res.json()).data?.status === 'in_review', res?.status());
      });

      // 4. Security approves it in Human Tasks, where every review is decided, which publishes it.
      await step('4 Nadia approves the module in Human Tasks and it publishes', async () => {
        const nadia = await signIn(browser, consoleUrl, NADIA, errors);
        const J = await headers(JAMES);
        const waiting = (await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}`, { headers: J }))).versions.find((v) => v.status === 'in_review');
        await nadia.goto(`${consoleUrl}/reviews?review=${waiting.reviewId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const decided = armed(nadia.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/reviews/${waiting.reviewId}/decision`), { timeout: 60_000 }));
        await nadia.getByRole('button', { name: 'Approve and publish' }).click({ timeout: 120_000 });
        const res = await decided;
        const after = (await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}`, { headers: J })));
        check('4 Nadia approves the module in Human Tasks and it publishes', res?.status() === 200 && after?.status === 'published', { status: res?.status(), state: after?.status });
      });

      // 5. The maintainers tries each operation with no workflow approval: the read for real, the write from the stub.
      await step('5 James tries the read for real and the write from the stub, as owner', async () => {
        const panel = james.getByTestId('module-test-panel');
        const results = {};
        for (const op of ['get_account', 'place_hold']) {
          // Each operation is tried on its own workbench.
          await james.goto(`${consoleUrl}/tools/${moduleId}/operations/${op}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await panel.waitFor({ timeout: 120_000 });
          // The panel starts on the mock; the real call is the Real target.
          await panel.getByRole('radio', { name: 'Real' }).or(panel.getByRole('button', { name: 'Real' })).first().click();
          const input = panel.locator('#t-accountId');
          if (await input.count()) await input.fill('CHQ-2219');
          const ran = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/tool-modules/${moduleId}/test`), { timeout: 60_000 }));
          await panel.getByRole('button', { name: 'Run' }).click();
          const res = await ran;
          const text = res ? await res.text() : '';
          results[op] = { status: res?.status(), sent: JSON.parse(res?.request().postData() ?? '{}'), ...required({ status: res?.status() ?? 0, data: text ? JSON.parse(text).data : undefined, text }, `test run of ${op}`) };
        }
        const read = results.get_account;
        const write = results.place_hold;
        check(
          '5 James runs the read and the write for real, as owner',
          read?.status === 200 && read.stubbed === false && read.reachedHost === stack.bank.host && write?.status === 200 && write.stubbed === false && write.reachedHost === stack.bank.host,
          { read: { status: read?.status, decision: read?.decision, reasons: read?.reasons, stubbed: read?.stubbed, reachedHost: read?.reachedHost, sent: read?.sent }, write: { status: write?.status, decision: write?.decision, reasons: write?.reasons, stubbed: write?.stubbed, sent: write?.sent } },
        );
      });

      // 6. Grant both operations to Branch Concierge, save the draft and publish it.
      await step('6 James grants both operations to Branch Concierge and publishes it', async () => {
        // Approvals are off by default (2026-11-01): steps 8 and 9 prove a held chat write, so the team turns tool
        // write approvals on here, after step 5's owner run of the write.
        await setWriteApprovals(samInOps, true);
        // The two-person rule on: James, a Builder, may decide reviews but not his own write, so Maya decides it in
        // step 9. Step 9b turns it off again.
        await twoPersonRule(samInOps, true);
        await james.goto(`${consoleUrl}/build/agents/${AGENT}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        // Tools are granted on the agent's Tools tab; the page saves each edit into its draft by itself; the save after the last grant holds every tool.
        const patched = armed(james.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${AGENT}/spec` && ['get_account', 'place_hold'].every((op) => (r.request().postData() ?? '').includes(`"${op}"`)), { timeout: 60_000 }));
        // The demo agent holds two tools this stack's directory does not offer; a publish is refused while it does.
        await removeStaleTools(james);
        await grantTools(james, ['get_account', 'place_hold'], JAMES);
        const patchRes = await patched;
        const saved = patchRes ? (await patchRes.json()).data : undefined;
        await james.getByTestId('request-agent-publish').click({ timeout: 60_000 });
        const publish = james.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
        await publish.getByLabel('What changed').fill('Holds API operations');
        const requested = armed(james.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${AGENT}/publish-requests`), { timeout: 60_000 }));
        await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
        const pubRes = await requested;
        const review = pubRes ? (await pubRes.json()).data : undefined;
        const held = saved?.spec?.toolIds ?? saved?.toolIds ?? [];
        check('6 James grants both operations to Branch Concierge and publishes it', patchRes?.status() === 200 && held.includes('get_account') && held.includes('place_hold') && pubRes?.status() === 201 && review?.status === 'approved', { patch: patchRes?.status(), toolIds: held, publish: pubRes?.status(), review: review?.status });
      });

      // 7. A chat read runs through the gateway.
      await step('7 a chat read runs get_account', async () => {
        await chat(james, consoleUrl, 'call get_account {"accountId": "CHQ-2219"}');
        const replied = await james.getByText('Here is what I found.').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
        check('7 a chat read runs get_account', replied, (await james.locator('main').innerText().catch(() => '')).slice(-400));
      });

      // 8. A chat write waits for an approval and sends nothing. Step 5's real write is already in the log, so steps 8
      // and 9 count the writes sent after it.
      let heldThread;
      let before = 0;
      const sentWrites = async () => ((await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}/activity`, { headers: await headers(JAMES) })))?.recent ?? []).filter((c) => c.target === 'place_hold' && c.status === 'ok').length;
      await step('8 a chat write holds for approval', async () => {
        before = await sentWrites();
        await chat(james, consoleUrl, 'call place_hold {"accountId": "CHQ-2219"}');
        heldThread = /\/chat\/([^/?#]+)/.exec(james.url())?.[1];
        // The person who asked waits on someone else: the card names who decides, with no Approve of his own.
        const card = await james.getByTestId('approval-waiting-on').last().waitFor({ timeout: 60_000 }).then(() => true, () => false) && (await james.getByRole('button', { name: /^Approve/ }).count()) === 0;
        const after = await sentWrites();
        check('8 a chat write holds for approval', card && after === before, { card, before, after, thread: heldThread });
      });

      // 9. An approver on the module's team decides it in Reviews; the write runs once.
      await step('9 Maya approves the held write in Reviews and it runs once', async () => {
        const maya = await signIn(browser, consoleUrl, MAYA, errors);
        await openHeldChatWrite(maya, consoleUrl, heldThread);
        const decided = armed(maya.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 60_000 }));
        // Approve and Reject sit in the task bar above the form, not inside it.
        await maya.getByTestId('task-bar-decide').getByRole('button', { name: 'Approve', exact: true }).click();
        const res = await decided;
        // The approval resumes the conversation, which then makes the call; give it a moment to land.
        let sent = before;
        for (let i = 0; i < 10 && sent === before; i++) {
          sent = await sentWrites();
          if (sent === before) await new Promise((r) => setTimeout(r, 2_000));
        }
        check('9 Maya approves the held write in Reviews and it runs once', res?.status() === 200 && sent === before + 1, { decision: res?.status(), before, sent });
      });

      // 9b. With the two-person rule off James may decide his own write: his card offers Approve, and the write waits
      // for that click. An approval is always a decision someone made.
      await step("9b James's own chat write waits for his Approve click", async () => {
        await twoPersonRule(samInOps, false);
        const first = await sentWrites();
        await chat(james, consoleUrl, 'call place_hold {"accountId": "CHQ-2219"}');
        const approve = james.getByRole('button', { name: 'Approve', exact: true }).last();
        const offered = await approve.waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const waiting = await sentWrites();
        if (offered) {
          await approve.click();
          const confirm = james.getByRole('button', { name: 'Approve and run' });
          if (await confirm.waitFor({ timeout: 5_000 }).then(() => true, () => false)) await confirm.click();
        }
        let sent = waiting;
        for (let i = 0; i < 10 && sent === first; i++) {
          await new Promise((r) => setTimeout(r, 2_000));
          sent = await sentWrites();
        }
        check("9b James's own chat write waits for his Approve click", offered && waiting === first && sent === first + 1, { offered, first, waiting, sent });
      });

      // 10. The module's Activity tab shows the calls.
      await step("10 the module's Activity tab lists the get_account call", async () => {
        await james.goto(`${consoleUrl}/tools/${moduleId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const loaded = armed(james.waitForResponse((r) => r.request().method() === 'GET' && r.url().endsWith(`/v1/tool-modules/${moduleId}/activity`), { timeout: 60_000 }));
        await james.getByRole('tab', { name: /^Activity/ }).click({ timeout: 60_000 });
        const res = await loaded;
        const body = res ? (await res.json()).data : undefined;
        const shown = await james.getByText(/get[_ ]account/i).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        check("10 the module's Activity tab lists the get_account call", res?.status() === 200 && shown && (body?.recent ?? []).some((c) => c.target === 'get_account' && c.status === 'ok'), { status: res?.status(), shown });
      });

      // 11. An operation that stops being offered shows on the agent as no longer offered, with Remove.
      await step('11 a hidden operation shows as no longer offered on the agent, with Remove', async () => {
        const J = await headers(JAMES);
        const detail = (await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}`, { headers: J })));
        const op = detail.operations.find((o) => o.name === 'get_account');
        const hid = await fetch(`${tools}/v1/tool-modules/${moduleId}/operations/${op.id}`, { method: 'PATCH', headers: J, body: JSON.stringify({ enabled: false }) });
        const pub = await fetch(`${tools}/v1/tool-modules/${moduleId}/versions`, { method: 'POST', headers: J, body: JSON.stringify({ note: 'get_account hidden' }) });
        // Hiding an operation is a major change: it opens a Security review, and calls and grants keep the published
        // operation until Nadia approves (tools-service served_operations). The module is read as its owner, since
        // Security's own team does not see Operations' modules.
        const N = await headers(NADIA, 'team_security');
        const waitingAgain = ((await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}`, { headers: J })))?.versions ?? []).find((v) => v.status === 'in_review');
        const approved = waitingAgain ? ((await approveToolReview(moduleId, N, J)).status === 'published' ? 200 : 'not published') : 'no review';
        // agents-service keeps each tenant's tool directory for 30 s (activities/tool_directory.py, ttl_s), so the hidden
        // operation is offered until that answer expires; the page is reopened until it is not, for at most 45 s.
        // Grants no longer offered are listed under the tools picker, not inside a dialog.
        const grant = james.getByTestId('agent-tools-rows');
        let stale = false;
        for (const until = Date.now() + 45_000; !stale && Date.now() < until; ) {
          await james.goto(`${consoleUrl}/build/agents/${AGENT}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          stale = await grant.getByText('No longer offered').waitFor({ timeout: 5_000 }).then(() => true, () => false);
          if (!stale) await james.waitForTimeout(5_000);
        }
        const remove = stale && (await grant.getByRole('button', { name: /Remove/ }).count()) > 0;
        // What agents-service holds, so a failure says which side kept offering the operation.
        const viewAgent = (await setup(await fetch(`${agents}/v1/agents/${AGENT}`, { headers: J })));
        const offered = ((await setup(await fetch(`${agents}/v1/tools?pageSize=200`, { headers: J })))?.data ?? []).filter((t) => t.id === 'get_account').map((t) => t.moduleId);
        const opsNow = (await setup(await fetch(`${tools}/v1/tool-modules/${moduleId}`, { headers: J })));
        check('11 a hidden operation shows as no longer offered on the agent, with Remove', hid.status === 200 && pub.status === 200 && approved === 200 && stale && remove, { hide: hid.status, publish: pub.status, approved, stale, remove, toolIds: viewAgent?.toolIds, staleToolIds: viewAgent?.staleToolIds, offeredBy: offered, status: opsNow?.status, enabled: opsNow?.operations?.find((o) => o.name === 'get_account')?.enabled, pending: opsNow?.pendingChanges?.length });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: { bank: true, gateway: true } },
);

finish();
