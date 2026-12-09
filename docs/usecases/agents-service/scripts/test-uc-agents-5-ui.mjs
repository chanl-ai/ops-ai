// uc-agents-5 a person sets up a new agent tab by tab and tests it in chat, ui layer:
// docs/usecases/agents-service/set-up-and-test-an-agent.md. One walk over all nine tabs of a new agent's page. After
// the Instructions tab the test chat must answer with a finished reply; every tab must open without a 4xx or 5xx,
// a page error, a Gone tool or a sideways scroll at 390.
// Demo stack by default. STG_ORIGIN (with STG_EMAIL, STG_PASSWORD) walks a running console instead, such as the
// review copy on this machine or staging, through the staging-host guard; WALK_HEADED=1 shows the browser.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { check, consoleSignIn, evidenceDir, finish, requireStagingOrigin, withUiStack } from '@ops-ai/usecase-runner/harness';

import { ask, fitsPhone, goneTools, launch, openTab, watch } from '../../lib/agent_walk.mjs';

const SHOTS = evidenceDir('agents-5', 'uc');
const NAME = `Walk check ${new Date().toISOString().slice(5, 16).replace(/[-:T]/g, '')}`;
const ROLE = 'Answers questions about branch opening hours for a retail bank.';

async function walk(consoleUrl, email, password) {
  mkdirSync(SHOTS, { recursive: true });
  const browser = await launch();
  try {
    const signInErrors = [];
    const page = await consoleSignIn(browser, consoleUrl, email, password, signInErrors);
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
    const agentId = made ? decodeURIComponent(new URL(page.url()).pathname.split('/')[3]) : '';
    let c = clean({ agentId });
    check('1 a blank agent is created from the New agent page and opens on Instructions', made && c.ok, c.detail);
    if (!made) return;

    // The test chat answers as the new agent, and the reply finishes without a stopped or refused marker.
    await openTab(page, consoleUrl, agentId, 'instructions');
    const reply = await ask(page, 'In one sentence, what is your name and what do you do?');
    await shot('instructions-chat-1440');
    c = clean();
    // The demo stack's scripted model answers from fixed lines and cannot speak to the role, so the role check binds
    // only on a running console with a real model (STG_ORIGIN).
    const onRole = /hours|branch/i.test(reply.text);
    const realModel = Boolean(process.env.STG_ORIGIN);
    check('2 the test chat gives a finished reply (about the agent role on a real model)', reply.ok && (onRole || !realModel) && c.ok, { why: reply.why, onRole, realModel, said: reply.text.slice(-200), ...c.detail });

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
    let n = 3;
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
    check(`${n++} the test chat still gives a finished reply after the loop change`, again.ok && c.ok, { why: again.why, ...c.detail });
    check(`${n++} no page errors at sign-in`, !signInErrors.length, signInErrors.slice(0, 2));
  } finally {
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
