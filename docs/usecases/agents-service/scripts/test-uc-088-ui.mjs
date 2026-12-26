// uc-088 a builder sets the limits callers override within and publishes them with the agent, ui layer:
// docs/usecases/agents-service/agent-limits-published.md. Headless Chromium against a console signed in through
// platform-service, its Agents on the agents service on the scripted model. The agent page offers only controls the
// runtime acts on. James requests each publish and Maya, the team's approver, approves it: a requester does not decide.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { AGENTS_PORT, approvePublishRequest, asRole, check, chromium, consoleSignIn, evidenceDir, expectSampleData, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { specBody } from '../../lib/agent_save.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
let J = {};
const armed = (p) => (p.catch(() => undefined), p);
const NAME = `Limits Checker ${Math.random().toString(36).slice(2, 6)}`;
const api = async (path, init = {}) => (await fetch(`${agents}${path}`, { ...init, headers: { ...J, 'Content-Type': 'application/json', ...(init.headers ?? {}) } })).json();

expectSampleData('/data/secrets', '/settings/security/egress');
await withUiStack(async (consoleUrl) => {
  J = await asRole('builder', 'team_ops');
  const maya = await asRole('approver', 'team_ops');
  const browser = await chromium.launch();
  try {
    const errors = [];
    const page = await consoleSignIn(browser, consoleUrl, 'j.richardson@harborpine.example', 'northfield-demo', errors);
    await page.setViewportSize({ width: 1440, height: 900 });

    // A published agent granted a read and a write tool, made through the API so the page under test is the editor.
    const created = (await api('/v1/agents', { method: 'POST', body: JSON.stringify({ name: NAME, role: 'Checks wires before they leave' }) })).data;
    // Edits save into the one draft, so the version to publish is the one the edit answers with.
    const edited = (await api(`/v1/agents/${created.id}/spec`, { method: 'PUT', body: JSON.stringify(await specBody(agents, J, created.id, { toolIds: ['lookup_account', 'place_wire_hold'], note: 'tools' })) })).data;
    await approvePublishRequest((await api(`/v1/agents/${created.id}/publish-requests`, { method: 'POST', body: JSON.stringify({ version: edited.version, note: 'first' }) })).data, maya);

    // Two chats with the agent, so Recent runs has rows to show from the API.
    const chats = [];
    for (let i = 0; i < 2; i++) chats.push((await api('/chat/threads', { method: 'POST', body: JSON.stringify({ agentId: created.id, kbIds: [] }) })).data?.id);
    // Each part of the agent is a tab of its own page: Channels, Usage, Limits and the settings beside the test panel.
    const tab = async (name, testId) => {
      await page.goto(`${consoleUrl}/build/agents/${created.id}${name ? `/${name}` : ''}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId(testId).first().waitFor({ timeout: 120_000 });
    };
    await tab('channels', 'embed-agent');
    const ways = await page.locator('main').innerText();
    check('the Channels tab names Chat among the ways to reach the agent', /Ways to reach it/.test(ways) && /\bChat\b/.test(ways), ways.slice(0, 300));
    await tab('limits', 'agent-limits');
    // Masking is enforced, so its switch shows; When unsure is not enforced, so it does not.
    check('only enforced guardrail settings are shown', (await page.locator('#g-pii').count()) === 1 && (await page.locator('#g-unsure').count()) === 0 && (await page.locator('#g-max').count()) === 1);
    // Eval runs score a dataset on the newest version (agent_registry.CONTROLS), so the Evals tab is offered.
    check('the Evals tab is offered', (await page.getByTestId('agent-evals-tab-trigger').count()) === 1);
    const runs = (await api(`/v1/agents/${created.id}/runs`)).data ?? [];
    // Recent runs sits on the Usage tab.
    await tab('usage', 'agent-usage');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="recent-runs-card"] li').length === n, runs.length, { timeout: 30_000 }).catch(() => undefined);
    const rows = await page.getByTestId('recent-runs-card').locator('li').count();
    check('the Usage tab lists the agent\'s recent runs from the API', runs.length === 2 && rows === runs.length && chats.every((t) => runs.some((r) => r.threadId === t)), { rows, runs: runs.map((r) => r.threadId), chats });
    // The temperature switch alone: on with Default left empty saves once and stays saved, whatever temperature the
    // agent has of its own; off again leaves the agent as it was; an emptied limit number is a field error, not a save.
    const specUrl = (id) => `${agents}/v1/agents/${id}/spec`;
    const stateNow = () => page.locator('[data-testid="save-state"]').first().getAttribute('data-state');
    for (const [label, own, range] of [['no temperature of its own', undefined, { min: 0, max: 1 }], ['its own 0.7', 0.7, { min: 0, max: 1 }], ['its own 1.3', 1.3, { min: 0, max: 1.3 }]]) {
      const made = (await api('/v1/agents', { method: 'POST', body: JSON.stringify({ name: `${NAME} ${label}`, role: 'Checks wires before they leave' }) })).data;
      if (own !== undefined) await api(specUrl(made.id).replace(agents, ''), { method: 'PUT', body: JSON.stringify(await specBody(agents, J, made.id, { modelSettings: { temperature: own } })) });
      const was = (await api(`/v1/agents/${made.id}/spec`)).data.spec;
      await page.goto(`${consoleUrl}/build/agents/${made.id}/limits`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('agent-limits').first().waitFor({ timeout: 120_000 });
      let saves = 0;
      let sent = 0;
      const count = (r) => { if (r.method() === 'PUT' && r.url() === specUrl(made.id)) saves += 1; };
      page.on('request', count);
      await page.locator('#lim-temp').click();
      const emptyDefault = (await page.locator('#lim-temp-default').inputValue()) === '';
      // Ten seconds: three times the wait after which an unsaved draft is sent again.
      await page.waitForTimeout(10_000);
      const on = (await api(`/v1/agents/${made.id}/spec`)).data.spec;
      const publishOn = await page.getByTestId('request-agent-publish').isEnabled();
      check(`switched on with Default empty, an agent with ${label} saves once, reads Saved and can be published`, emptyDefault && saves === 1 && (await stateNow()) === 'saved' && publishOn && JSON.stringify(on.limits?.temperature) === JSON.stringify(range) && on.modelSettings?.temperature === own, { emptyDefault, saves, state: await stateNow(), publishOn, limit: on.limits?.temperature, temperature: on.modelSettings?.temperature });
      const saved = () => armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === specUrl(made.id), { timeout: 60_000 }));
      const offSaved = saved();
      await page.locator('#lim-temp').click();
      await offSaved;
      await page.waitForTimeout(5_000);
      const off = (await api(`/v1/agents/${made.id}/spec`)).data.spec;
      check(`switched off again, the agent with ${label} has no range, keeps its temperature and has nothing left to save`, saves === 2 && (await stateNow()) === 'saved' && off.limits?.temperature === undefined && JSON.stringify(off.modelSettings) === JSON.stringify(was.modelSettings), { saves, state: await stateNow(), was: was.modelSettings, off: off.modelSettings, limits: off.limits });
      if (own === undefined) {
        // An emptied Highest or budget Default would be stored as the service's own number: it is refused on the page.
        const onSaved = saved();
        await page.locator('#lim-temp').click();
        await onSaved;
        await page.waitForTimeout(2_000);
        sent = saves;
        await page.locator('#lim-temp-max').fill('');
        await page.locator('#lim-budget').click();
        await page.locator('#lim-budget-default').fill('');
        await page.locator('#lim-instr').focus();
        await page.waitForTimeout(6_000);
        const said = await page.getByTestId('agent-limits').innerText();
        const held = (await api(`/v1/agents/${made.id}/spec`)).data.spec;
        const stateEmpty = await stateNow();
        const marked = (await page.locator('#lim-temp-max').getAttribute('aria-invalid')) === 'true' && (await page.locator('#lim-budget-default').getAttribute('aria-invalid')) === 'true';
        check('an emptied limit number is a field error, is marked, is not saved and the page does not read Saved', saves === sent && stateEmpty !== 'saved' && marked && (said.match(/Enter a number\./g) ?? []).length === 2 && JSON.stringify(held.limits?.temperature) === JSON.stringify(range) && held.limits?.budget === undefined, { sent, saves, stateEmpty, marked, said: said.slice(0, 400), held: held.limits });
        mkdirSync(evidenceDir('uc-088'), { recursive: true });
        await page.screenshot({ path: join(evidenceDir('uc-088'), 'limit-number-empty.png'), fullPage: false });
      }
      const specNow = async () => (await api(`/v1/agents/${made.id}/spec`)).data.spec;
      const settle = async (act) => {
        const done = saved();
        await act();
        await done;
        await page.waitForTimeout(5_000);
      };
      if (own === undefined) {
        // Back to the saved range, budget off again: nothing is left to save.
        await page.locator('#lim-budget').click();
        await page.locator('#lim-temp-max').fill('1');
        await page.locator('#lim-temp-max').blur();
        await page.waitForTimeout(4_000);
        check('the numbers put back as they were saved leave nothing to save', saves === sent && (await stateNow()) === 'saved', { sent, saves, state: await stateNow() });
        // Lowest raised together with another limit: one save, and no temperature becomes the agent's own.
        let before = saves;
        await settle(async () => {
          await page.locator('#lim-instr').click();
          await page.locator('#lim-temp-min').fill('0.2');
          await page.locator('#lim-temp-min').blur();
        });
        let now = await specNow();
        check('Lowest raised with another limit changed is one save, reads Saved and leaves the model settings alone', saves === before + 1 && (await stateNow()) === 'saved' && JSON.stringify(now.limits?.temperature) === JSON.stringify({ min: 0.2, max: 1 }) && now.limits?.callersMayAddInstructions === true && now.modelSettings?.temperature === undefined, { saves, before, state: await stateNow(), limits: now.limits, modelSettings: now.modelSettings });
      }
      if (own === 0.7) {
        // On again and the page opened again: Default shows the agent's own temperature. Emptied, it stays the agent's.
        await settle(() => page.locator('#lim-temp').click());
        await page.goto(`${consoleUrl}/build/agents/${made.id}/limits`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.locator('#lim-temp-default').waitFor({ timeout: 120_000 });
        const shown = await page.locator('#lim-temp-default').inputValue();
        const before = saves;
        await settle(async () => {
          await page.locator('#lim-temp-default').fill('');
          await page.locator('#lim-instr').click();
        });
        let now = await specNow();
        check('Default emptied with another limit changed reads Saved and the agent keeps its 0.7', shown === '0.7' && saves === before + 1 && (await stateNow()) === 'saved' && now.modelSettings?.temperature === 0.7 && now.limits?.callersMayAddInstructions === true, { shown, saves, before, state: await stateNow(), modelSettings: now.modelSettings });
        await settle(async () => {
          await page.locator('#lim-temp-default').fill('0.4');
          await page.locator('#lim-temp-default').blur();
        });
        now = await specNow();
        check('a typed Default is stored as the agent\'s temperature', (await stateNow()) === 'saved' && now.modelSettings?.temperature === 0.4 && JSON.stringify(now.limits?.temperature) === JSON.stringify({ min: 0, max: 1 }), { state: await stateNow(), modelSettings: now.modelSettings, limit: now.limits?.temperature });
      }
      page.off('request', count);
    }
    await tab('limits', 'agent-limits');

    // A temperature default above its highest is refused by the server, naming the limit, and nothing is saved.
    const limits = page.getByTestId('agent-limits');
    // Edits save themselves into the one draft when a field is left, or after 3 seconds with no change; each wait is armed first.
    const nextPatch = () => armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${created.id}/spec`, { timeout: 60_000 }));
    const before = (await api(`/v1/agents/${created.id}`)).data.version;
    // The switch saves its starting range on its own; the refusal is the save that carries the 0.9 default.
    const refusedP = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${created.id}/spec` && /"temperature":0\.9\b/.test(r.request().postData() ?? ''), { timeout: 60_000 }));
    await limits.locator('#lim-temp').click();
    await limits.locator('#lim-temp-max').fill('0.7');
    await limits.locator('#lim-temp-default').fill('0.9');
    await limits.getByLabel('Callers may switch off place_wire_hold').click();
    await limits.locator('#lim-instr').click();
    const refused = await refusedP;
    const refusal = refused ? (await refused.json()).error : undefined;
    check('an out-of-range default is refused with 422 naming limits.temperature.default', refused?.status() === 422 && refusal?.code === 'invalid_limits' && refusal?.message.startsWith('limits.temperature.default'), { status: refused?.status(), refusal });
    // The header's save state reads Not saved and carries the server's reason as its detail.
    const saveState = page.locator('[data-testid="save-state"][data-state="failed"]').first();
    const failed = await saveState.waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const reason = failed ? (await saveState.getAttribute('title')) ?? '' : '';
    const shownError = failed && reason.startsWith('limits.temperature');
    // Leaving a field saves the valid range first, so the version may have moved; what the refusal guarantees is that the
    // 0.9 default it refused is not what the agent holds.
    const heldNow = JSON.stringify((await api(`/v1/agents/${created.id}`)).data);
    check('the refused save changed nothing and the page says why', !/"temperature":0\.9\b/.test(heldNow) && shownError, { shownError, reason, holds09: /"temperature":0\.9\b/.test(heldNow) });
    // A refused draft is not sent again by itself: only a change or Retry sends it.
    let resent = 0;
    const countPatch = (r) => { if (r.method() === 'PUT' && r.url() === `${agents}/v1/agents/${created.id}/spec`) resent += 1; };
    page.on('request', countPatch);
    await page.waitForTimeout(4_000);
    const retryP = nextPatch();
    await page.getByTestId('save-state-retry').click();
    const retried = await retryP;
    page.off('request', countPatch);
    check('a refused draft waits for a change or Retry instead of resending every second', resent === 1 && retried?.status() === 422, { resent, retried: retried?.status() });
    const shots = evidenceDir('uc-088');
    mkdirSync(shots, { recursive: true });
    await page.screenshot({ path: join(shots, 'agent-save-retry.png'), fullPage: false });

    const savedP = nextPatch();
    await limits.locator('#lim-temp-default').fill('0.4');
    const savedRes = await savedP;
    const saved = savedRes ? (await savedRes.json()).data : undefined;
    // The spec keeps the callers' range in its limits and the default as the agent's own model setting.
    const doc = saved?.spec ?? {};
    const want = { min: 0, max: 0.7, default: 0.4 };
    // Over a published version, the first save opens the one draft: the next version number.
    check('the save opens the draft over the published version, with the limits as set', savedRes?.status() === 200 && saved?.version === before + 1 && JSON.stringify(doc.limits?.temperature) === JSON.stringify({ min: 0, max: 0.7 }) && doc.modelSettings?.temperature === 0.4 && JSON.stringify(doc.limits?.switchableToolIds) === '["lookup_account"]' && doc.limits?.callersMayAddInstructions === true, { before, version: saved?.version, status: savedRes?.status(), limits: doc.limits, modelSettings: doc.modelSettings });
    const versions = (await api(`/v1/agents/${created.id}/versions`)).data;
    check('the version history names the change', versions[0]?.changes?.includes('Changed caller limits'), versions[0]?.changes);

    // Published through the same review as the agent: the reviewer sees the limits being approved.
    await page.getByTestId('request-agent-publish').click();
    const publish = page.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
    await publish.getByLabel('What changed').fill('Caller limits');
    const requested = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${created.id}/publish-requests`), { timeout: 60_000 });
    await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
    const review = (await (await requested).json()).data;
    const reviewed = review?.agentPublish?.limits;
    check('the publish review carries the limits', JSON.stringify(reviewed?.temperature) === JSON.stringify(want) && JSON.stringify(reviewed?.switchableToolIds) === '["lookup_account"]' && reviewed?.callersMayAddInstructions === true, reviewed);
    await approvePublishRequest(review, maya);
    const live = (await api(`/v1/agents/${created.id}`)).data;
    check('the draft that was saved is the published version', live.publishedVersion === saved?.version && JSON.stringify(live.limits) === JSON.stringify(reviewed), { publishedVersion: live.publishedVersion, saved: saved?.version, live: live.limits });

    // Show steps under the test reply names the review the write paused on: a test is a real chat, so it opens the
    // review a run would. The API's single-turn harness names the same approval, and whether deciding it needs a step-up.
    await tab('', 'agent-test-panel');
    const panel = page.getByTestId('agent-test-panel');
    await panel.getByLabel('Message').fill('Place a 24-hour hold on wire W-88213');
    await panel.locator('button[aria-label="Send"]').click();
    // The submit button reads Stop while the reply streams; the reply has ended when it reads Send again.
    await panel.locator('button[aria-label="Stop"]').waitFor({ timeout: 10_000 }).catch(() => undefined);
    await panel.locator('button[aria-label="Stop"]').waitFor({ state: 'detached', timeout: 120_000 });
    await page.waitForTimeout(1500);
    await panel.getByTestId('show-steps-toggle').last().click();
    const paused = await panel.getByTestId('test-would-pause').first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
    const said = paused ? await panel.getByTestId('test-would-pause').first().innerText() : '';
    const turn = (await api(`/v1/agents/${created.id}/test`, { method: 'POST', body: JSON.stringify({ message: 'Place a 24-hour hold on wire W-88213' }) })).data;
    const would = turn?.wouldPause;
    check('the test panel names the review the write paused on, and its step-up', paused && !!would && said.includes('step-up') === !!would.stepUp, { said, would });
    // Caps are optional numbers: empty is no cap, and a real agent may set a large one.
    await tab('limits', 'agent-limits');
    const capsSaved = nextPatch();
    await page.locator('#g-max').fill('');
    await page.locator('#g-model-calls').fill('40');
    const caps = (await (await capsSaved)?.json().catch(() => null))?.data?.spec?.loop;
    check('an empty cap saves as no cap and a large one as itself', !!caps && caps.maxToolCalls === undefined && caps.maxSteps === 40, caps);
    check('no page errors', errors.length === 0, errors);
    // 13. The stack runs no tools-service: its pages draw sample data and ask the console's own address for nothing.
    const own = [];
    page.on('request', (r) => {
      const url = new URL(r.url());
      if (url.origin === new URL(consoleUrl).origin && url.pathname.startsWith('/v1/')) own.push(url.pathname);
    });
    for (const path of ['/data/secrets', '/settings/security/egress']) {
      await page.goto(`${consoleUrl}${path}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByText('Sample data: this page is not connected to a service yet.').waitFor({ timeout: 120_000 });
      await page.waitForLoadState('networkidle');
    }
    check('with no tools-service, the secrets and egress pages show sample data and call no /v1 route on the console’s own address', own.length === 0, own);
  } finally {
    await browser.close();
  }
}, { platform: true });

finish();
