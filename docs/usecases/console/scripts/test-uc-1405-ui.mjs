// uc-1405 a paused agent stops the publish of a workflow that runs it, ui layer:
// docs/usecases/console/paused-agent-stops-a-publish.md. One builder makes an agent and a workflow whose step runs it,
// pauses the agent, reads what Publish says and resumes the agent from its page, on the script's own stack or on staging
// (uiTarget, every name prefixed and cleaned up). The team's publishes go live at once for this script; a team whose
// publishes wait for a reviewer stops it in the setup.
import { check, chromium, consoleSignIn, finish, houseCheck, shootBothWidths, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';
import { agentInWorkflow, aiSteps, step } from '../../lib/workflow_editor.mjs';

const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });
const AGENT = T.name('Payee checker (uc-1405)', 'label');
const FLOW_ID = T.name('uc1405_payee');

const live = async (asked) => {
  if (asked.status !== 'approved') throw new Error(`this script needs a team whose publishes go live without a review; this one's publish is ${asked.status}`);
};

async function body(consoleUrl) {
  // A policy change refuses the tokens issued before it, so the person signs in after it.
  const J = await T.headers();
  const browser = await chromium.launch();
  const errors = [];
  let paused;
  const pause = (id, on) => fetch(`${T.agents}/v1/agents/${id}/paused`, { method: 'POST', headers: J, body: JSON.stringify({ paused: on }) });
  const isPaused = async (id) => (await (await fetch(`${T.agents}/v1/agents/${id}`, { headers: J })).json()).data?.paused;
  try {
    // What the script needs first; a refusal is one line that says which, and nothing after it runs.
    const made = await step('0 the agent and the workflow that runs it are live', () => agentInWorkflow({ agents: T.agents, headers: J, names: { agent: AGENT, flowId: FLOW_ID, flow: T.name('New payee check (uc-1405)', 'label') }, approve: live }));
    if (!made) return;
    const { agent, saveCopy } = made;
    const isOff = await step('0 the agent is paused', async () => {
      paused = agent.id;
      const answer = await pause(agent.id, true);
      if (answer.status !== 200) throw new Error(`this script needs a person who may pause an agent of the team (${answer.status})`);
      return true;
    });
    if (!isOff) return;
    const page = await consoleSignIn(browser, consoleUrl, T.email, T.password, errors);
    const openPublish = async () => {
      await page.goto(`${consoleUrl}/build/workflows/definitions/${FLOW_ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
      await page.getByTestId('definition-publish').click();
    };
    const said = `${AGENT} is paused. Resume it to publish.`;

    // The row sends the builder to the agent: the fix is a resume there and not a change to the workflow.
    await step('1 Publish lists the paused agent with Open agent and no Fix, and cannot be sent', async () => {
      // A second problem on another step, so the dialog shows a Fix row beside the agent's row. Saved through the API:
      // this step is about the dialog, not the editor.
      const brokePut = await saveCopy(5);
      await openPublish();
      await page.getByTestId('definition-publish-blockers').waitFor({ timeout: 30_000 });
      const listed = await page.getByTestId('definition-publish-blockers').innerText();
      const openAgent = page.getByTestId('definition-publish-open-agent');
      const opens = await openAgent.count();
      const href = opens === 1 ? await openAgent.getAttribute('href') : null;
      // The agent's row: the one problem row holding the paused message, with Open agent in it and no Fix.
      const pausedRow = page.getByTestId('definition-publish-problem-row').filter({ hasText: said });
      const rowHasNoFix = (await pausedRow.count()) === 1
        && (await pausedRow.getByTestId('definition-publish-open-agent').count()) === 1
        && (await pausedRow.getByTestId('definition-publish-fix').count()) === 0;
      const fixes = await page.getByTestId('definition-publish-fix').count();
      const submitOff = await page.getByTestId('definition-publish-submit').isDisabled();
      await shootBothWidths(page, 'console', 'uc-1405-publish-paused-agent', async () => page.waitForTimeout(300));
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.keyboard.press('Escape');
      check(
        '1 Publish lists the paused agent with Open agent and no Fix, and cannot be sent',
        brokePut === 200 && listed.includes(said) && listed.includes('Used by step Check payee') && opens === 1 && href === `/build/agents/${agent.id}` && rowHasNoFix && fixes >= 1 && submitOff,
        { brokePut, listed, opens, href, rowHasNoFix, fixes, submitOff },
      );
    });

    // The other problem fixed, the builder resumes the agent on its page, and Publish lists nothing.
    await step('2 once the agent is resumed on its page, Publish lists nothing', async () => {
      await page.goto('about:blank');
      const fixPut = await saveCopy({ limit: '$.input.limit', reason: '$.input.reason' });
      const wasPaused = await isPaused(agent.id);
      await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: 'More actions' }).click();
      await page.getByRole('menuitem', { name: /Resume agent/ }).click();
      // Resume asks no confirmation; its toast says the agent runs again.
      await page.getByText(`Resumed ${AGENT}`).waitFor({ state: 'visible', timeout: 30_000 });
      let resumed = false;
      for (let tries = 0; tries < 30 && !resumed; tries += 1) {
        resumed = (await isPaused(agent.id)) === false;
        if (!resumed) await page.waitForTimeout(1000);
      }
      await openPublish();
      await page.getByTestId('definition-publish-next').waitFor({ timeout: 30_000 });
      const left = await page.getByTestId('definition-publish-blockers').count();
      const leftText = left ? await page.getByTestId('definition-publish-blockers').innerText() : '';
      check('2 once the agent is resumed on its page, Publish lists nothing', fixPut === 200 && wasPaused === true && resumed && left === 0, { fixPut, wasPaused, resumed, left, leftText });
      await page.keyboard.press('Escape');
    });
    check('no page errors', errors.length === 0, errors);
  } finally {
    await browser.close();
    // A step that failed between the pause and the resume leaves the agent serving again before the sweep deletes it.
    if (paused) {
      if (await isPaused(paused)) await pause(paused, false);
      houseCheck('the agent is not left paused', (await isPaused(paused)) === false);
    }
  }
}

try {
  await withUiStack(
    async (consoleUrl) => {
      const was = await step('0 AI steps are on for the team', () => aiSteps(T, true));
      if (was === undefined) return;
      try {
        await body(consoleUrl);
      } finally {
        await aiSteps(T, was);
      }
    },
    { platform: true },
  );
} finally {
  // Runs whether the checks passed or not: deletes everything the run's prefix made.
  T.cleanUp();
}

finish();
