// uc-agents-5 a person sets up a new agent tab by tab and tests it in chat, ui layer:
// docs/usecases/agents-service/set-up-and-test-an-agent.md. One walk over all nine tabs of a new agent's page. After
// the Instructions tab the test chat must answer with a finished reply; every tab must open without a 4xx or 5xx,
// a page error, a Gone tool or a sideways scroll at 390. Then the agent is published and a chat embed answers from it:
// its page refuses the delete and says why, at 1440 and at 390; with the embed retired the delete goes through. The walk
// deletes its own agent at the end, even on a failure.
// Demo stack by default. STG_ORIGIN (with STG_EMAIL, STG_PASSWORD) walks a running console instead, such as the
// review copy on this machine or staging, through the staging-host guard; WALK_HEADED=1 shows the browser.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { AGENTS_PORT, PLATFORM_PORT, check, consoleSignIn, evidenceDir, finish, requireStagingOrigin, withUiStack } from '@ops-ai/usecase-runner/harness';

import { ask, fitsPhone, goneTools, launch, openTab, watch } from '../../lib/agent_walk.mjs';

const SHOTS = evidenceDir('agents-5', 'uc');
const NAME = `Walk check ${new Date().toISOString().slice(5, 16).replace(/[-:T]/g, '')}`;
const ROLE = 'Answers questions about branch opening hours for a retail bank.';
// The demo stack always runs the scripted model; only a running console can have a real one, and the runner passes the
// owner's approval on as APPROVED_REAL_CALLS.
const REAL_MODEL = Boolean(process.env.STG_ORIGIN) && Number.parseInt(process.env.APPROVED_REAL_CALLS ?? '', 10) > 0;
const EMBED = 'Help site';
// What the page says while a chat embed answers from the agent (apps/console/src/lib/agent-use.ts, agent-page.tsx).
const MENU_REASON = 'Answers a chat embed';
const DANGER_TEXT = `The chat embed ${EMBED} answers from it. Retire it on Channels first.`;

/**
 * The walk's person on the services, for the two things a page cannot set up before the check: publishing the walk's
 * agent and adding a chat embed to it. `call` answers { status, data } and does not throw on a refusal, so a refused
 * call shows up in the check's detail instead of ending the walk.
 */
async function signInServices(consoleUrl, email, password) {
  const deployed = Boolean(process.env.STG_ORIGIN);
  const platform = deployed ? `${consoleUrl}/api/platform` : `http://127.0.0.1:${PLATFORM_PORT}`;
  const agents = deployed ? `${consoleUrl}/api/agents` : `http://127.0.0.1:${AGENTS_PORT}`;
  const signIn = await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) });
  const { token, principal } = (await signIn.json()).data;
  const team = principal?.teamId ?? principal?.teamIds?.[0];
  const headers = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...(team ? { 'X-Team-Id': team } : {}) };
  return async (method, path, body) => {
    const res = await fetch(`${agents}${path}`, { method, headers, ...(body ? { body: JSON.stringify(body) } : {}) });
    const text = await res.text();
    let data;
    try {
      data = JSON.parse(text).data;
    } catch {
      data = undefined;
    }
    return { status: res.status, data, text: text.slice(0, 160) };
  };
}

// The agents list answers a page inside the envelope ({ data: { data: [...], pagination } }); the graphs list answers
// the bare array. Read as a bare array, the agents list reads as no list at all.
const rowsOf = (answer) => (Array.isArray(answer) ? answer : Array.isArray(answer?.data) ? answer.data : null);

/** Deletes the walk's agent from its page, as a person does: More actions, Delete agent, type the name, Delete. */
async function removeAgent(page, consoleUrl, agentId) {
  // A failed check can leave the page at 390; the menu below is the desktop one.
  await page.setViewportSize({ width: 1440, height: 900 });
  await openTab(page, consoleUrl, agentId, 'instructions');
  await page.getByRole('button', { name: 'More actions' }).first().click({ timeout: 30_000 });
  await page.getByRole('menuitem', { name: /Delete agent/ }).click({ timeout: 30_000 });
  await page.getByTestId('delete-agent-confirm-input').fill(NAME, { timeout: 30_000 });
  await page.getByTestId('delete-agent-confirm-btn').click({ timeout: 30_000 });
  // The page goes back to the Agents list only after the delete succeeded (agent-page.tsx, DeleteDialog onConfirm).
  return page.waitForURL((u) => new URL(u).pathname.replace(/\/$/, '') === '/build/agents', { timeout: 30_000 }).then(() => true, () => false);
}

async function walk(consoleUrl, email, password) {
  mkdirSync(SHOTS, { recursive: true });
  const browser = await launch();
  let page;
  let agentId = '';
  let api;
  let embedId = '';
  let n = 3;
  try {
    const signInErrors = [];
    page = await consoleSignIn(browser, consoleUrl, email, password, signInErrors);
    await page.setViewportSize({ width: 1440, height: 900 });
    const seen = watch(page, consoleUrl);
    const clean = (extra = {}) => {
      const got = seen.take();
      return { ok: !got.bad.length && !got.errors.length, detail: { ...extra, ...(got.bad.length ? { bad: got.bad.slice(0, 4) } : {}), ...(got.errors.length ? { errors: got.errors.slice(0, 2) } : {}) } };
    };
    const shot = (name) => page.screenshot({ path: join(SHOTS, `${name}.png`) });

    // A blank agent from the New agent page, so the walk never edits a seeded agent.
    await page.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('builder-blank').click({ timeout: 60_000 });
    await page.locator('#blank-name').fill(NAME);
    await page.locator('#blank-role').fill(ROLE);
    await page.getByTestId('blank-create').click();
    const made = await page.waitForURL(/\/build\/agents\/[^/]+\/instructions/, { timeout: 60_000 }).then(() => true, () => false);
    agentId = made ? decodeURIComponent(new URL(page.url()).pathname.split('/')[3]) : '';
    let c = clean({ agentId });
    check('1 a blank agent is created from the New agent page and opens on Instructions', made && c.ok, c.detail);
    if (!made) return;

    // The test chat answers as the new agent, and the reply finishes without a stopped or refused marker.
    await openTab(page, consoleUrl, agentId, 'instructions');
    const reply = await ask(page, 'In one sentence, what is your name and what do you do?');
    await shot('instructions-chat-1440');
    c = clean();
    // The scripted model (the demo stack, and every hosted run) answers from fixed lines and cannot speak to the role, so
    // a finished, non-empty reply is all it can show. The role judgement binds only when a running console is walked
    // with real model calls approved: the runner keeps model keys out of the run unless APPROVED_REAL_CALLS is positive
    // (packages/usecase-runner/src/run.ts), and staging's own chat model can be a fake.
    const onRole = /hours|branch/i.test(reply.text);
    check('2 the test chat gives a finished, non-empty reply (about the agent role on a real model)', reply.ok && (onRole || !REAL_MODEL) && c.ok, { why: reply.why, realModel: REAL_MODEL, onRole, said: reply.text.slice(0, 200) || reply.tail, ...c.detail });
    console.log(`NOTE newest reply: ${JSON.stringify(reply.text.slice(0, 120))}`);
    if (!REAL_MODEL) console.log('SKIP the reply is not judged on the agent role: needs a real model (STG_ORIGIN and APPROVED_REAL_CALLS=<n>)');

    // Each tab opens, shows its main part, has no Gone tool and fits at 390.
    const TABS = [
      ['tools', 'agent-tools-picker'],
      ['knowledge', 'agent-knowledge-tab-trigger'],
      ['loop', 'agent-loop'],
      ['helpers', 'agent-helpers'],
      ['evals', 'agent-evals-tab'],
      // A draft has no channels yet: the tab opens on the trigger alone; channel rows appear after publish.
      ['channels', 'agent-channels-tab-trigger'],
      ['versions', 'version-history'],
      ['settings', 'agent-model-limits'],
    ];
    for (const [tab, part] of TABS) {
      const active = await openTab(page, consoleUrl, agentId, tab);
      const shown = await page.getByTestId(part).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const gone = await goneTools(page);
      await shot(`${tab}-1440`);
      const phone = await fitsPhone(page);
      c = clean({ active, shown, gone, over: phone.over });
      check(`${n++} the ${tab} tab opens with its main part, no Gone tool, and fits at 390`, active && shown && !gone.length && phone.ok && c.ok, c.detail);
    }

    // The loop choice saves: Single is picked and the save leaves no error.
    await openTab(page, consoleUrl, agentId, 'loop');
    await page.getByTestId('agent-loop-card-single').click();
    const save = page.getByTestId('agent-loop-save');
    const canSave = await save.isEnabled().catch(() => false);
    if (canSave) await save.click();
    await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => undefined);
    c = clean({ canSave });
    check(`${n++} the Single loop is chosen and saved`, canSave && c.ok, c.detail);

    // The chat still answers after the loop change.
    const again = await ask(page, 'What can you help me with?');
    c = clean();
    console.log(`NOTE newest reply: ${JSON.stringify(again.text.slice(0, 120))}`);
    check(`${n++} the test chat still gives a finished reply after the loop change`, again.ok && c.ok, { why: again.why, said: again.text.slice(0, 200) || again.tail, ...c.detail });
    check(`${n++} no page errors at sign-in`, !signInErrors.length, signInErrors.slice(0, 2));

    // The agent is published and a chat embed named Help site answers from it, as a customer's page would. Both go
    // through the services: the embed is made on the Channels tab by a person, and this step is about what the agent's
    // page then says. The service refuses to delete an agent such an embed still serves (409 in_use), so the page must
    // not offer the delete either, and must name the embed.
    // The agent's page is left first. Open while the service publishes the agent, its publish check and preview (asked
    // for the draft) are read again for a version that is no longer a draft and answer 422, which says nothing about
    // the page a person opens onto an agent that is already published.
    await page.goto(`${consoleUrl}/build/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => undefined);
    clean();
    let setup = { signedIn: false, published: false, embed: false, ownWorkflow: false };
    try {
      api = await signInServices(consoleUrl, email, password);
      const draft = await api('GET', `/v1/agents/${encodeURIComponent(agentId)}`);
      const requested = await api('POST', `/v1/agents/${encodeURIComponent(agentId)}/publish-requests`, { version: draft.data?.version, note: 'First publish' });
      const live = await api('GET', `/v1/agents/${encodeURIComponent(agentId)}`);
      const made = await api('POST', '/v1/widget-deployments', { name: EMBED, agentId, origins: ['https://help.harborpine.example'] });
      embedId = made.status === 201 ? String(made.data?.id ?? '') : '';
      // The agent's own one-step workflow goes with it on delete; seeing it here makes step 15's "gone" mean something.
      const graphs = await api('GET', '/v1/graphs');
      setup = {
        signedIn: true,
        published: requested.status === 201 && Boolean(live.data?.publishedVersion),
        embed: Boolean(embedId),
        ownWorkflow: (rowsOf(graphs.data) ?? []).some((g) => g.name === `agent:${agentId}`),
        ...(requested.status === 201 && live.data?.publishedVersion ? {} : { publish: `${requested.status} ${requested.text}` }),
        ...(embedId ? {} : { embedCall: `${made.status} ${made.text}` }),
      };
    } catch (e) {
      setup = { ...setup, error: String(e).slice(0, 160) };
    }

    // The Settings tab holds the Danger zone. It reads the embeds after the page draws, so its text is waited for.
    await openTab(page, consoleUrl, agentId, 'settings');
    const dangerRow = page.locator('li').filter({ hasText: 'Delete this agent' }).first();
    const dangerDelete = dangerRow.getByRole('button', { name: 'Delete', exact: true });
    const dangerShown = await page.getByText(DANGER_TEXT, { exact: true }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const dangerRead = (await dangerRow.innerText().catch(() => '')).replace(/\s+/g, ' ');
    const dangerOff = await dangerDelete.isDisabled().catch(() => false);
    await dangerRow.scrollIntoViewIfNeeded({ timeout: 2_000 }).catch(() => undefined);
    await shot('delete-blocked-1440');

    await page.getByRole('button', { name: 'More actions' }).first().click({ timeout: 30_000 });
    const deleteItem = page.getByRole('menuitem', { name: /Delete agent/ });
    const reasonShown = await deleteItem.filter({ hasText: MENU_REASON }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const menuOff = (await deleteItem.getAttribute('aria-disabled', { timeout: 5_000 }).catch(() => null)) === 'true';
    const menuRead = (await deleteItem.innerText({ timeout: 5_000 }).catch(() => '')).replace(/\s+/g, ' ');
    await page.keyboard.press('Escape');

    // At 390 the same Danger zone text must be on screen, inside the page, with its Delete still off.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(400);
    await dangerRow.scrollIntoViewIfNeeded({ timeout: 2_000 }).catch(() => undefined);
    const phoneText = page.getByText(DANGER_TEXT, { exact: true });
    const phoneShown = await phoneText.isVisible().catch(() => false);
    const phoneBox = await phoneText.boundingBox().catch(() => null);
    const phoneFits = Boolean(phoneBox) && phoneBox.x >= 0 && phoneBox.x + phoneBox.width <= 391;
    const phoneOff = await dangerDelete.isDisabled().catch(() => false);
    await shot('delete-blocked-390');
    await page.setViewportSize({ width: 1440, height: 900 });

    c = clean({ ...setup, embedId, menu: menuRead, dangerZone: dangerRead, menuOff, dangerOff, phoneShown, phoneFits, phoneOff });
    check(
      '14 a published agent a chat embed answers from cannot be deleted: the menu and the Danger zone say why, at 1440 and 390',
      setup.published && setup.embed && setup.ownWorkflow && reasonShown && menuOff && dangerShown && dangerOff && phoneShown && phoneFits && phoneOff && c.ok,
      c.detail,
    );
  } finally {
    // The walk's agent goes at the end of every run, whichever step failed, so a staging team never collects drafts. An
    // embed that still answers from it blocks the delete, so it is retired first, as the page tells a person to.
    if (agentId && page) {
      api ??= await signInServices(consoleUrl, email, password).catch(() => undefined);
      const retired = embedId && api ? (await api('POST', `/v1/channels/${encodeURIComponent(embedId)}/retire`).catch(() => undefined))?.status : 'no embed';
      const gone = await removeAgent(page, consoleUrl, agentId).catch((e) => String(e).slice(0, 200));
      // After a delete the page is on the Agents list: the agent is no row there, in the service's list, nor a workflow.
      await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => undefined);
      // Read inside main: the "Deleted <name>" toast outside it carries the name too.
      const onList = gone === true ? await page.locator('main').getByText(NAME).count().catch(() => -1) : null;
      const listed = api ? rowsOf((await api('GET', `/v1/agents?search=${encodeURIComponent(NAME)}`).catch(() => undefined))?.data) : null;
      const graphs = api ? rowsOf((await api('GET', '/v1/graphs').catch(() => undefined))?.data) : null;
      const inList = listed ? listed.some((a) => a.id === agentId) : null;
      const ownWorkflow = graphs ? graphs.some((g) => g.name === `agent:${agentId}`) : null;
      // A fixed number: an early failure leaves `n` short of the page's step 15.
      check(
        '15 with the embed retired the agent is deleted from its page, leaves the Agents list and its agent:<id> workflow is gone',
        gone === true && onList === 0 && inList === false && ownWorkflow === false,
        { agentId, retired, gone, onList, inList, ownWorkflow },
      );
      // Left behind by a delete the page would not do (the check above is already recorded): the service's own delete.
      if (gone !== true && api) await api('DELETE', `/v1/agents/${encodeURIComponent(agentId)}`).catch(() => undefined);
    }
    await browser.close();
  }
}

if (process.env.STG_ORIGIN) {
  const origin = requireStagingOrigin(process.env.STG_ORIGIN);
  await walk(origin, process.env.STG_EMAIL, process.env.STG_PASSWORD);
} else {
  await withUiStack((consoleUrl) => walk(consoleUrl, 'j.richardson@harborpine.example', 'northfield-demo'), { demo: true });
}
finish();
