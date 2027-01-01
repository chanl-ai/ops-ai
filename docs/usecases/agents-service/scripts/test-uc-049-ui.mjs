// uc-049 a write runs only after as many people as its policy names approve it, ui layer:
// docs/usecases/agents-service/write-approval-policy.md. A bank write whose policy needs two approvers is granted to a
// new agent. James's chat drafts it; Maya approves in Human Tasks and the write waits for a second person; Maya cannot
// count twice; Priya approves and the write runs once. A second write is left with both approvals saved and nothing
// sent on, and Priya approves it again. Platform sign-in, the fake bank on https, the scripted model.
import { execFileSync } from 'node:child_process';
import { AGENTS_PORT, TOOLS_PORT, approveToolReview, check, chromium, consoleSignIn, finish, pgUrl, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, PRIYA, as, until } from '../../lib/workflow_ui.mjs';
import { specBody } from '../../lib/agent_save.mjs';

const SAM = 's.adeyemi@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const RUN = Math.random().toString(36).slice(2, 7);
const WRITE = `freeze_account_${RUN}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const call = async (method, url, headers, body) => {
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
};

/** Approves the open held write on the decision form as the signed-in person, confirming with the password. */
async function approve(page) {
  const form = page.getByTestId('review-decision-form');
  await form.waitFor({ timeout: 60_000 });
  // The button counts the approvals so far ("Approve · 1 of 2"). In Human Tasks it sits in the task's pinned bar, outside
  // the decision form, so it is found on the page.
  const button = page.getByTestId('review-approve');
  if (!(await button.isEnabled().catch(() => false))) return { status: 0, said: (await form.innerText()).replace(/\s+/g, ' ') };
  const sent = page.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
  await button.click();
  const reauth = page.getByRole('dialog').filter({ hasText: /Confirm it|password/i });
  if (await reauth.waitFor({ timeout: 10_000 }).then(() => true, () => false)) {
    await reauth.getByLabel(/password/i).first().fill(PASSWORD);
    await reauth.getByRole('button', { name: /confirm|sign in|continue/i }).last().click();
  }
  const res = await sent;
  return { status: res?.status() ?? 0, said: (await page.locator('main').innerText().catch(() => '')).replace(/\s+/g, ' ') };
}

await withUiStack(
  async (consoleUrl, stack) => {
    const S = await as(SAM, 'team_security');
    await call('POST', `${tools}/v1/egress/hosts`, S, { value: stack.bank.host, note: 'uc-049' });
    await call('POST', `${tools}/v1/egress/ranges`, S, { value: stack.bank.range, note: 'uc-049' });
    // A module with one write whose policy needs two approvers, reviewed by Security and published.
    const J = await as(JAMES);
    const made = await call('POST', `${tools}/v1/tool-modules/blank`, J, { displayName: `Accounts ${RUN}`, name: `accounts-${RUN}`, type: 'http' });
    const moduleId = made.data?.id;
    const added = await call('POST', `${tools}/v1/tool-modules/${moduleId}/operations`, J, { name: WRITE, description: 'Freeze an account', access: 'write', method: 'POST', url: `https://${stack.bank.host}/v1/accounts/{accountId}/holds` });
    const opId = added.data?.operations?.find((o) => o.name === WRITE)?.id;
    await call('PATCH', `${tools}/v1/tool-modules/${moduleId}/operations/${opId}`, J, { approvers: 2 });
    await call('POST', `${tools}/v1/tool-modules/${moduleId}/reviews`, J, { note: 'uc-049' });
    await approveToolReview(moduleId, await as(NADIA, 'team_security'), J);
    // agents-service reads the tool directory through a 30-second cache; the grant names the write once it is offered.
    await until(async () => ((await call('GET', `${agents}/v1/tools/options?search=${WRITE}`, J)).data?.data ?? []).some((o) => o.id === WRITE), 60);
    const agent = (await call('POST', `${agents}/v1/agents`, J, { name: `Freezer ${RUN}`, role: 'Freezes accounts' })).data;
    const granted = (await call('PUT', `${agents}/v1/agents/${agent.id}/spec`, J, await specBody(agents, J, agent.id, { toolIds: [WRITE] }))).data;
    await call('POST', `${agents}/v1/agents/${agent.id}/publish-requests`, J, { version: granted.version, note: 'uc-049' });
    const ran = async () => ((await call('GET', `${tools}/v1/executions?tool=${WRITE}`, J)).data?.data ?? []).filter((r) => r.status === 'ok');

    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      /** James asks for the write in a new chat; answers the chat's id and whether its approval card waits. */
      const draft = async (accountId) => {
        await james.goto(`${consoleUrl}/chat?agent=${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const box = james.getByRole('textbox', { name: /Message|Ask/ }).first();
        await box.waitFor({ timeout: 60_000 });
        await box.fill(`call ${WRITE} ${JSON.stringify({ accountId })}`);
        const sent = james.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }).catch(() => undefined);
        await james.locator('button[aria-label="Send"]').first().click();
        await sent;
        await james.waitForURL(/\/chat\/[^/?#]+$/, { timeout: 60_000 }).catch(() => undefined);
        const waiting = await james.getByTestId('approval-waiting-on').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
        return { thread: /\/chat\/([^/?#]+)/.exec(james.url())?.[1], waiting };
      };
      const { thread, waiting } = await draft('CHQ-2219');
      check('2 the chat drafts the write and it waits for approval', waiting && (await ran()).length === 0, { waiting, thread });

      const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(thread ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByTestId('review-decision-form').waitFor({ timeout: 60_000 }).catch(() => undefined);
      const queued = (await maya.locator('main').innerText().catch(() => '')).replace(/\s+/g, ' ');
      const ready = await maya.getByTestId('review-approve').isEnabled().catch(() => false);
      const first = await approve(maya);
      check('3 Maya sees the held write waiting for her in Human Tasks, approves it, and the write waits for a second person with nothing run', queued.includes(WRITE) && ready && first.status === 200 && (await ran()).length === 0 && /second|1 of 2|another/i.test(first.said), { names: queued.includes(WRITE), ready, status: first.status, said: first.said.slice(0, 300) });

      await maya.reload({ waitUntil: 'domcontentloaded' });
      const again = await approve(maya);
      check('4 Maya cannot approve it a second time, and still nothing has run', first.status === 200 && again.status !== 200 && (await ran()).length === 0, { status: again.status, said: again.said.slice(0, 300) });

      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      await priya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(thread ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const second = await approve(priya);
      const rows = await until(async () => {
        const r = await ran();
        return r.length ? r : undefined;
      }, 60);
      check('5 Priya approves as the second person, and the write runs once', second.status === 200 && rows?.length === 1, { status: second.status, runs: rows?.length });

      // Both approvals saved and nothing sent on: the state a decision leaves when its next call fails. Priya's two rows
      // (the call and the answer) are Maya's under her name, and the third says enough people agreed, as the second
      // approval writes it (store/reviews.py `approve`), since the stack cannot fail between the two.
      const held = await draft('CHQ-3380');
      await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(held.thread ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const one = await approve(maya);
      const copied = (step, from) => `INSERT INTO review_approvals (thread_id, step, approver, input_hash, approved_at, tenant_id, team_id) SELECT thread_id, ${step}, '${PRIYA}', input_hash, approved_at, tenant_id, team_id FROM review_approvals WHERE thread_id = '${held.thread}' AND approver = '${from}'`;
      const saved = execFileSync('psql', [pgUrl(), '-v', 'ON_ERROR_STOP=1', '-c', copied('step', MAYA), '-c', `${copied("step || ':agreed'", PRIYA)} AND step LIKE 'review:%'`], { encoding: 'utf8' });
      await priya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(held.thread ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await priya.getByTestId('review-decision-form').waitFor({ timeout: 60_000 }).catch(() => undefined);
      const label = (await priya.getByTestId('review-approve').innerText().catch(() => '')).trim();
      const resent = await approve(priya);
      const after = await until(async () => {
        const r = await ran();
        return r.length > 1 ? r : undefined;
      }, 60);
      check('7 with both approvals saved and nothing sent on, Priya approves again and the write runs once', held.waiting && one.status === 200 && /^INSERT 0 2\s+INSERT 0 1$/.test(saved.trim()) && label === 'Approve' && resent.status === 200 && after?.length === 2, { waiting: held.waiting, first: one.status, saved: saved.trim(), label, status: resent.status, runs: after?.length, said: resent.said.slice(0, 300) });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: { bank: true, gateway: true } },
);

finish();
