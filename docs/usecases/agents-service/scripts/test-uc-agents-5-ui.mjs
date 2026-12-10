// uc-agents-5 a person sets up a new agent tab by tab and tests it in chat, ui layer:
// docs/usecases/agents-service/set-up-and-test-an-agent.md. One walk over all nine tabs of a new agent's page. After
// the Instructions tab the test chat must answer with a finished reply; every tab must open without a 4xx or 5xx,
// a page error, a Gone tool or a sideways scroll at 390. The walk deletes its own agent at the end, even on a failure.
// Demo stack by default. STG_ORIGIN (with STG_EMAIL, STG_PASSWORD) walks a running console instead, such as the
// review copy on this machine or staging, through the staging-host guard; WALK_HEADED=1 shows the browser.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { check, consoleSignIn, evidenceDir, finish, requireStagingOrigin, withUiStack } from '@ops-ai/usecase-runner/harness';

import { ask, fitsPhone, goneTools, launch, openTab, watch } from '../../lib/agent_walk.mjs';

const SHOTS = evidenceDir('agents-5', 'uc');
const NAME = `Walk check ${new Date().toISOString().slice(5, 16).replace(/[-:T]/g, '')}`;
const ROLE = 'Answers questions about branch opening hours for a retail bank.';
// The demo stack always runs the scripted model; only a running console can have a real one, and the runner passes the
// owner's approval on as APPROVED_REAL_CALLS.
const REAL_MODEL = Boolean(process.env.STG_ORIGIN) && Number.parseInt(process.env.APPROVED_REAL_CALLS ?? '', 10) > 0;

/** Deletes the walk's agent from its page, as a person does: More actions, Delete agent, type the name, Delete. */
async function removeAgent(page, consoleUrl, agentId) {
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
  } finally {
    // The walk's agent goes at the end of every run, whichever step failed, so a staging team never collects drafts.
    if (agentId && page) {
      const gone = await removeAgent(page, consoleUrl, agentId).catch((e) => String(e).slice(0, 200));
      // A fixed number: an early failure leaves `n` short of the page's step 14.
      check("14 the walk's own agent is deleted from its page", gone === true, { agentId, gone });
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
