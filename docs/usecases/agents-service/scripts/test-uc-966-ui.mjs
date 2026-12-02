// uc-966, ui layer: docs/usecases/workflows/an-agent-step-holds-a-write-for-approval.md. James runs a workflow whose agent
// step freezes a disputed bank account; the write needs approval. The run waits and the write waits for Maya in Human
// Tasks; James sees no Approve of his own; Maya approves at 1440 wide and the run finishes with the hold made once. A second
// run is rejected by Maya at 390 wide: the run stops with her reason shown and no second hold. Each screen is read at both
// widths. Platform sign-in, the fake bank on https, the fake model's `Freeze the disputed account` rule, a workflow worker.
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative } from 'node:path';
import { AGENTS_PORT, ROOT, TOOLS_PORT, approveToolReview, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, as, readRunPage, saveAndPublish, settled, start, twoPersonRuleOn, until, writeApprovalsOn } from '../../lib/workflow_ui.mjs';
import { specBody } from '../../lib/agent_save.mjs';

const SAM = 's.adeyemi@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const RUN = Math.random().toString(36).slice(2, 7);
const WRITE = `freeze_account_${RUN}`;
const ACCOUNT = 'CHQ-2219';
const WF = `uc966_freeze_${RUN}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const call = async (method, url, headers, body) => {
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
};
const WIDTHS = [[1440, 1000], [390, 844]];

// The fake model calls the write when a message says "Freeze the disputed account" and names a CHQ number.
const RULES_DIR = mkdtempSync(join(tmpdir(), 'uc966-model-'));
writeFileSync(join(RULES_DIR, 'script.json'), JSON.stringify({ rules: [{ when: 'Freeze the disputed account.*?(?P<account>CHQ-\\d+)', tool: WRITE, arguments: { accountId: '{account}' } }] }));

/** Which decision form the review page shows: approve and reject buttons, or the options of a step's own review. */
async function formOf(page) {
  const buttons = page.getByTestId('review-decision-form');
  const options = page.getByTestId('option-decision-form');
  await Promise.race([buttons.waitFor({ timeout: 60_000 }), options.waitFor({ timeout: 60_000 })]).catch(() => undefined);
  return (await buttons.count()) ? 'buttons' : (await options.count()) ? 'options' : 'none';
}

/** Decides the open task as the signed-in person: Approve confirms with the password, Reject needs a reason. */
async function decide(page, option, reason) {
  const form = await formOf(page);
  const sent = page.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
  if (form === 'buttons') {
    const button = page.getByTestId(option === 'approve' ? 'review-approve' : 'review-reject');
    if (!(await button.isEnabled().catch(() => false))) return { status: 0, form };
    if (reason) await page.locator('#decision-reason').fill(reason);
    await button.click();
  } else if (form === 'options') {
    const wanted = option === 'approve' ? /approv/i : /reject|declin/i;
    const names = await page.locator('[data-testid^="option-"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-testid')));
    const pick = names.find((n) => /^option-[a-z]+$/i.test(n ?? '') && wanted.test(n ?? ''));
    if (!pick) return { status: 0, form, names };
    await page.getByTestId(pick).click();
    if (reason) await page.getByTestId('option-reason').fill(reason);
    await page.getByTestId('decide').click();
  } else {
    return { status: 0, form };
  }
  const reauth = page.getByRole('dialog').filter({ hasText: /Confirm it|password/i });
  if (await reauth.waitFor({ timeout: 10_000 }).then(() => true, () => false)) {
    await reauth.getByLabel(/password/i).first().fill(PASSWORD);
    await reauth.getByRole('button', { name: /confirm|sign in|continue/i }).last().click();
  }
  const res = await sent;
  return { status: res?.status() ?? 0, form };
}

/** Opens `url` at each width and returns what `read` finds there, plus whether the page scrolls sideways. */
async function atBothWidths(page, url, read) {
  const out = [];
  for (const [width, height] of WIDTHS) {
    await page.setViewportSize({ width, height });
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    const found = await read();
    const sideways = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    out.push({ width, sideways, ...found });
  }
  return out;
}

try {
  await withUiStack(
    async (consoleUrl, stack) => {
      await stack.startWorker();
      await writeApprovalsOn();
      await twoPersonRuleOn();
      const S = await as(SAM, 'team_security');
      await call('POST', `${tools}/v1/egress/hosts`, S, { value: stack.bank.host, note: 'uc-966' });
      await call('POST', `${tools}/v1/egress/ranges`, S, { value: stack.bank.range, note: 'uc-966' });
      const J = await as(JAMES);
      const made = await call('POST', `${tools}/v1/tool-modules/blank`, J, { displayName: `Accounts ${RUN}`, name: `accounts-${RUN}`, type: 'http' });
      const moduleId = made.data?.id;
      const added = await call('POST', `${tools}/v1/tool-modules/${moduleId}/operations`, J, { name: WRITE, description: 'Freeze an account', access: 'write', method: 'POST', url: `https://${stack.bank.host}/v1/accounts/{accountId}/holds` });
      const opId = added.data?.operations?.find((o) => o.name === WRITE)?.id;
      await call('PATCH', `${tools}/v1/tool-modules/${moduleId}/operations/${opId}`, J, { approvers: 1, requiresApproval: true });
      await call('POST', `${tools}/v1/tool-modules/${moduleId}/reviews`, J, { note: 'uc-966' });
      await approveToolReview(moduleId, await as(NADIA, 'team_security'), J);
      await until(async () => ((await call('GET', `${agents}/v1/tools/options?search=${WRITE}`, J)).data?.data ?? []).some((o) => o.id === WRITE), 60);
      const agent = (await call('POST', `${agents}/v1/agents`, J, { name: `Account desk ${RUN}`, role: 'Freezes accounts' })).data;
      const granted = (await call('PUT', `${agents}/v1/agents/${agent.id}/spec`, J, await specBody(agents, J, agent.id, { toolIds: [WRITE] }))).data;
      await call('POST', `${agents}/v1/agents/${agent.id}/publish-requests`, J, { version: granted.version, note: 'uc-966' });
      const live = await saveAndPublish(J, {
        schemaVersion: 2,
        id: WF,
        name: `Freeze a disputed account ${RUN}`,
        nodes: [
          { id: 'start', type: 'ops.trigger.request', typeVersion: 1, parameters: {} },
          { id: 'freeze', type: 'ops.ai.agent', typeVersion: 1, name: 'Freeze the account', parameters: { agent: agent.id, prompt: 'Freeze the disputed account.', input: { account: '$.input.account' } } },
          { id: 'frozen', type: 'ops.flow.end', typeVersion: 1, parameters: { outcome: 'frozen' } },
          { id: 'stopped', type: 'ops.flow.end', typeVersion: 1, parameters: { outcome: 'stopped' } },
        ],
        connections: [
          { from: { node: 'start', port: 'payload' }, to: { node: 'freeze', port: 'in' } },
          { from: { node: 'freeze', port: 'ok' }, to: { node: 'frozen', port: 'in' } },
          { from: { node: 'freeze', port: 'error' }, to: { node: 'stopped', port: 'in' } },
        ],
      });
      check('setup: the workflow with the agent step goes live', live.live, { saved: live.saved.status, asked: live.asked.status });
      const holds = async () => ((await call('GET', `${tools}/v1/executions?tool=${WRITE}`, J)).data?.data ?? []).filter((r) => r.status === 'ok');
      const taskOf = (run) => run?.waiting?.payload?.review_id;
      const shown = (run) => ({ status: run?.status, outcome: run?.outcome, steps: (run?.steps ?? []).map((s) => `${s.nodeId}:${s.status}:${s.port ?? ''}:${String(JSON.stringify(s.output ?? '')).slice(0, 160)}`) });

      const browser = await chromium.launch();
      const errors = [];
      try {
        const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
        const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);

        const first = await start(J, WF, { account: ACCOUNT }, { mode: 'live' });
        const waiting = await settled(J, first, { orWaiting: true });
        check('1 James runs it: the run waits at the agent step and no hold has reached the bank', waiting?.status === 'waiting' && (await holds()).length === 0, shown(waiting));
        const task = taskOf(waiting);

        const asJames = await atBothWidths(james, `${consoleUrl}/workflows/runs/${first}`, async () => {
          await james.getByTestId('run-status').waitFor({ timeout: 60_000 });
          return { status: (await james.getByTestId('run-status').innerText()).trim() };
        });
        check('2 James reads his run at 1440 and 390: it is waiting', asJames.every((p) => /waiting/i.test(p.status) && p.sideways <= 0), asJames);

        const asMaya = await atBothWidths(maya, `${consoleUrl}/reviews?review=${encodeURIComponent(task ?? '')}`, async () => {
          await formOf(maya);
          const text = (await maya.locator('main').innerText().catch(() => '')).replace(/\s+/g, ' ');
          return { names: text.includes(WRITE), approve: await maya.getByTestId('review-approve').isEnabled().catch(() => false) || (await maya.getByTestId('option-decision-form').count()) > 0, text: text.slice(0, 300) };
        });
        check('3 Maya sees the held write waiting for her in Human Tasks at 1440 and 390, with Approve ready', Boolean(task) && asMaya.every((p) => p.names && p.approve && p.sideways <= 0), asMaya);

        const own = await atBothWidths(james, `${consoleUrl}/reviews?review=${encodeURIComponent(task ?? '')}`, async () => {
          await formOf(james);
          const text = (await james.locator('main').innerText().catch(() => '')).replace(/\s+/g, ' ');
          return { names: text.includes(WRITE), approve: await james.getByTestId('review-approve').isEnabled().catch(() => false) };
        });
        check('4 James, who started the run, has no Approve of his own at 1440 or 390', Boolean(task) && own.every((p) => p.names && !p.approve), own);

        await maya.setViewportSize({ width: 1440, height: 1000 });
        await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(task ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const approved = await decide(maya, 'approve');
        const done = await settled(J, first);
        const rows = await holds();
        check('5 Maya approves at 1440: the run finishes frozen and the hold is made once', approved.status === 200 && done?.outcome === 'frozen' && rows.length === 1, { decided: approved.status, holds: rows.length, ...shown(done) });

        const second = await start(J, WF, { account: ACCOUNT }, { mode: 'live' });
        const held = await settled(J, second, { orWaiting: true });
        const why = 'The account is under review, do not freeze it.';
        await maya.setViewportSize({ width: 390, height: 844 });
        await maya.goto(`${consoleUrl}/reviews?review=${encodeURIComponent(taskOf(held) ?? '')}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const rejected = await decide(maya, 'reject', why);
        const stopped = await settled(J, second);
        const page = await readRunPage(james, consoleUrl, second);
        check('6 Maya rejects at 390: the run stops with her reason shown and no second hold', rejected.status === 200 && stopped?.outcome === 'stopped' && JSON.stringify(stopped).includes(why) && (await holds()).length === 1, { decided: rejected.status, holds: (await holds()).length, ...shown(stopped) });
        check('7 James reads the stopped run: the outcome is stopped and the reason is on the page', page.outcome === 'stopped' && (await james.locator('main').innerText()).includes(why), { outcome: page.outcome });
        check('no page errors', errors.length === 0, errors);
      } finally {
        await browser.close();
      }
    },
    { platform: true, demo: true, fakeModelRules: relative(ROOT, RULES_DIR), tools: { bank: true, gateway: true }, agentsEnv: { OPS_FLAGS: '["agents_v2"]' } },
  );
} finally {
  rmSync(RULES_DIR, { recursive: true, force: true });
}

finish();
