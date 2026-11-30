// uc-114 get a publish reviewed, ui layer: docs/usecases/agents/get-a-publish-reviewed/page.md. Dev auto-approve is off on
// this run's agents service, so the team's setting decides. Ravi, a viewer, reads Publish reviews locked. Priya, an admin,
// sets Agents to Publish at once and James's publish goes live with no review; she sets Review every change and James's next
// publish is sent for review. Maya, a reviewer, approves it from Reviews and then finds the agent View only.
// Everything is made and read through the console, as the demo's people.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD, PRIYA } from '../../lib/workflow_ui.mjs';

const RAVI = 'r.menon@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
const NAME = `Branch desk ${Math.random().toString(36).slice(2, 6)}`;

async function openSettings(page, consoleUrl) {
  await page.goto(`${consoleUrl}/settings/policies/publish-reviews`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByRole('combobox', { name: 'Agents review' }).waitFor({ timeout: 60_000 });
}

async function setMode(page, label) {
  await page.getByRole('combobox', { name: 'Agents review' }).click();
  await page.getByRole('option', { name: label, exact: true }).click();
  // A new team already publishes at once, so choosing it again changes nothing and Save stays off.
  const save = page.getByRole('button', { name: 'Save', exact: true });
  if (!(await save.isEnabled())) return /Publish at once/.test(await page.getByRole('combobox', { name: 'Agents review' }).innerText());
  await save.click();
  return page.getByText('Saved publish reviews').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
}

/** Presses Request publish on the agent's page and returns what the dialog promised and what the page said after. */
async function publish(page, note) {
  await page.getByTestId('request-agent-publish').click({ timeout: 60_000 });
  await page.getByRole('dialog').getByLabel('What changed').fill(note);
  // The dialog says what will happen before the click; its button reads Publish or Request publish once it has checked.
  const confirm = page.getByTestId('confirm-agent-publish');
  await page.waitForFunction(() => !/Checking/.test(document.querySelector('[data-testid="confirm-agent-publish"]')?.textContent ?? 'Checking'), null, { timeout: 30_000 });
  const button = (await confirm.innerText()).trim();
  const immediately = /Publishes immediately/.test(await page.getByRole('dialog').innerText());
  await confirm.click();
  const toast = page.locator('[data-sonner-toast]').filter({ hasText: new RegExp(`^(Published|Sent) ${NAME}`) }).last();
  const text = await toast.innerText({ timeout: 30_000 }).catch(() => '');
  const link = (await toast.getByRole('button', { name: /Open review/ }).count()) > 0;
  return { button, immediately, text, link };
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const ravi = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
      await openSettings(ravi, consoleUrl);
      const locked = await ravi.getByRole('combobox', { name: 'Agents review' }).isDisabled();
      const saves = await ravi.getByRole('button', { name: 'Save', exact: true }).count();
      check('1 a viewer reads Publish reviews with its controls off and no Save', locked && saves === 0, { locked, saves });

      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      await openSettings(priya, consoleUrl);
      const atOnce = await setMode(priya, 'Publish at once');

      const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await james.goto(`${consoleUrl}/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByRole('button', { name: 'New agent' }).first().click({ timeout: 120_000 });
      const dialog = james.getByRole('dialog', { name: 'New agent' });
      await dialog.getByLabel('Name').fill(NAME);
      await dialog.getByLabel('Role').fill('Answers branch questions');
      await dialog.getByTestId('new-agent-submit').click();
      await james.waitForURL(/\/agents\/[^/]+(\/[a-z-]+)?([?#]|$)/, { timeout: 60_000 });
      const agentUrl = `${consoleUrl}${/\/(?:build\/)?agents\/[^/?#]+/.exec(new URL(james.url()).pathname)[0]}`;
      await james.getByTestId('agent-brief').waitFor({ timeout: 60_000 });
      const live = await publish(james, 'First publish');
      check(
        '2 under Publish at once the dialog says Publishes immediately and the page says Published, with no review link',
        atOnce && live.button === 'Publish' && live.immediately && live.text.startsWith(`Published ${NAME} v`) && !live.link,
        { atOnce, ...live },
      );

      const reviewed = await setMode(priya, 'Review every change');
      // The next version: the brief saves into the draft as it is typed.
      await james.goto(agentUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByRole('group', { name: 'Job' }).first().click({ timeout: 60_000 });
      await james.keyboard.type(' Greets every visitor by name.');
      await james.locator('[data-testid="save-state"]').filter({ hasText: 'Saved' }).first().waitFor({ timeout: 30_000 });
      const waiting = await publish(james, 'A second version');
      check(
        '3 under Review every change the dialog offers Request publish and the page says Sent for review, with an Open review button',
        reviewed && waiting.button === 'Request publish' && !waiting.immediately && waiting.text.startsWith(`Sent ${NAME} v`) && !!waiting.link,
        { reviewed, ...waiting },
      );

      const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      await maya.goto(`${consoleUrl}/reviews`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByText(NAME).first().click({ timeout: 120_000 });
      await maya.getByTestId('decision-panel').waitFor({ timeout: 120_000 });
      const approve = maya.getByRole('button', { name: /^Approve/ }).first();
      await approve.click({ timeout: 30_000 });
      // A decided task leaves the queue: Human Tasks says there is nothing left to decide.
      const decided = await maya.getByText('Nothing left to decide').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const panel = decided ? '' : (await maya.locator('main').innerText().catch(() => 'no page')).slice(0, 700);
      await maya.goto(agentUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const viewOnly = await maya.getByTestId('read-only-notice').waitFor({ timeout: 90_000 }).then(() => true, () => false);
      check('4 the reviewer approves the waiting request from Reviews, and the agent page tells her View only', decided && viewOnly, { decided, viewOnly, panel });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, agentsEnv: { OPS_REGISTRY_AUTO_APPROVE: 'false' } },
);

finish();
