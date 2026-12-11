// Proves the agent walk's detectors fail when they should, on a running console (STG_ORIGIN, STG_EMAIL, STG_PASSWORD):
// RED_AGENT's Tools tab must show its Gone tools, and RED_QUESTION (when set) must come back as a stopped reply.
// Exits 0 only when every detector fired.
import { consoleSignIn, requireStagingOrigin } from '@ops-ai/usecase-runner/harness';

import { ask, goneTools, launch, openTab, replyProblems } from '../../lib/agent_walk.mjs';

const origin = requireStagingOrigin(process.env.STG_ORIGIN);
const agent = process.env.RED_AGENT ?? 'ag_branch';
const browser = await launch();
let missed = 0;
try {
  const page = await consoleSignIn(browser, origin, process.env.STG_EMAIL, process.env.STG_PASSWORD, []);
  await openTab(page, origin, agent, 'tools');
  const gone = await goneTools(page);
  console.log(`${gone.length ? 'FIRED ' : 'MISSED'} Gone detector on ${agent}: ${JSON.stringify(gone)}`);
  if (!gone.length) missed++;
  // A reply stopped part-way: Stop is pressed while the answer streams, and the same check ask() uses must see it.
  await openTab(page, origin, agent, 'instructions');
  const panel = page.getByTestId('agent-test-panel');
  const box = panel.getByRole('textbox').first();
  const copiesBefore = await panel.getByRole('button', { name: 'Copy', exact: true }).count();
  await box.fill('List every branch with its opening hours, one per line, with a short note on each.');
  await box.press('Enter');
  await panel.locator('button[aria-label="Stop"]').first().waitFor({ timeout: 30_000 });
  await panel.locator('button[aria-label="Stop"]').click();
  const stopped = await replyProblems(panel, copiesBefore);
  console.log(`${stopped.markers.length ? 'FIRED ' : 'MISSED'} stopped-reply detector: ${JSON.stringify(stopped.markers)}, notice ${(stopped.settleMs / 1000).toFixed(1)} s after Stop`);
  if (!stopped.markers.length) missed++;
  if (process.env.RED_QUESTION) {
    const got = await ask(page, process.env.RED_QUESTION);
    console.log(`${got.ok ? 'MISSED' : 'FIRED '} refused-reply detector: ${got.why}`);
    if (got.ok) missed++;
  }
} finally {
  await browser.close();
}
process.exit(missed ? 1 : 0);
