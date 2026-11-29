// uc-953 a builder describes an agent and gets a draft, ui layer: docs/usecases/agents-service/a-builder-describes-an-agent-and.md.
// James presses New agent, describes a meter-read dispute desk and gets a draft back part by part from the chat builder
// at /build/agents/describe; he stops one draft, asks for a change with the parts he accepted, and creates the agent. A
// viewer gets the no-permission page, and a drafter that does not answer leaves a way to start a blank agent. Platform
// sign-in, fake model (the fixture answers the description's UC953-DESK marker).
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD } from '../../lib/workflow_ui.mjs';

const VIEWER = 'r.menon@harborpine.example';
const DESCRIPTION = 'UC953-DESK Answer meter-read disputes from the reads and the bill. Never change a bill.';
const DRAFT = '**/v1/agents/spec/draft';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Holds every draft request for `ms` before it reaches the service; a request the page cancels is dropped. */
async function hold(page, ms) {
  await page.route(DRAFT, async (route) => {
    await sleep(ms);
    try {
      await route.continue();
    } catch {
      // The page aborted the request (Stop) while it was held.
    }
  });
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const drafts = [];
      page.on('request', (r) => r.url().endsWith('/v1/agents/spec/draft') && r.method() === 'POST' && drafts.push(r.postDataJSON()));

      await page.goto(`${consoleUrl}/build/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('create-agent-button').click({ timeout: 120_000 });
      await page.getByTestId('builder-start').waitFor({ timeout: 60_000 });
      check('1 New agent opens the chat builder at /build/agents/describe', new URL(page.url()).pathname === '/build/agents/describe', { url: page.url() });

      // Stop: the request is held, Stop cancels it, and the description stays on screen.
      await hold(page, 15_000);
      await page.getByPlaceholder('An agent that…').fill(DESCRIPTION);
      await page.keyboard.press('Enter');
      await page.getByRole('button', { name: /stop/i }).click({ timeout: 10_000 });
      await page.getByTestId('builder-stopped').waitFor({ timeout: 10_000 });
      const kept = await page.getByTestId('builder-chat').innerText();
      check('4 Stop cancels the draft; the page says nothing was drafted and keeps the description', kept.includes('UC953-DESK') && (await page.getByTestId('builder-parts').count()) === 0, { kept: kept.slice(0, 300) });
      await page.unrouteAll({ behavior: 'ignoreErrors' });

      // A draft that takes longer than the client's usual 30 seconds still arrives, with the wait counted.
      await hold(page, 35_000);
      await page.getByRole('button', { name: 'Send again' }).click();
      await sleep(4_000);
      const counting = await page.getByRole('status').first().innerText();
      await page.getByTestId('builder-parts').waitFor({ timeout: 120_000 });
      check('3 a 35-second draft is waited for, and the status counts the seconds', /0:0[2-9]/.test(counting), { counting });
      await page.unrouteAll({ behavior: 'ignoreErrors' });

      // A follow-up carries the parts James accepted and skipped; the accepted instructions are not rewritten.
      await page.getByTestId('part-instructions-accept').click();
      await page.getByTestId('part-tests-skip').click();
      await page.getByPlaceholder(/Ask for a change/).fill('Also explain estimated reads.');
      await page.keyboard.press('Enter');
      await page.getByText('Added a line on estimated reads.').waitFor({ timeout: 120_000 });
      const follow = drafts.at(-1) ?? {};
      const instructions = await page.getByTestId('builder-parts').innerText();
      check(
        '5 a follow-up sends the accepted and skipped parts and the draft, and the accepted instructions stay',
        follow.accepted?.includes('instructions') && follow.skipped?.includes('tests') && !!follow.draft && !instructions.includes('REWRITTEN'),
        { accepted: follow.accepted, skipped: follow.skipped, hasDraft: !!follow.draft, parts: instructions.slice(0, 400) },
      );

      // Create: one POST with the spec, then the agent's Instructions tab.
      // Every listed part is decided before Create: accept what can be, skip the rest.
      const open = page.locator('[data-testid$="-accept"]:not([disabled])');
      while (await open.count()) await open.first().click();
      const left = page.locator('[data-testid^="part-"][data-testid$="-skip"]');
      while (await left.count()) await left.first().click();
      const creates = [];
      page.on('request', (r) => r.method() === 'POST' && /\/v1\/agents$/.test(r.url()) && creates.push(r.postDataJSON()));
      await page.getByTestId('builder-create').click();
      await page.waitForURL(/\/build\/agents\/[^/]+\/instructions/, { timeout: 60_000 });
      check('6 Create sends one POST with the spec and lands on the new agent’s Instructions tab', creates.length === 1 && creates[0]?.spec?.name === 'Meter-read dispute desk', { url: page.url(), posts: creates.length, name: creates[0]?.spec?.name });

      // No drafter: a 503 says so and links the blank create.
      await page.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.route(DRAFT, (route) =>
        route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'model_unavailable', message: 'Drafting is unavailable: no model gateway answers. Start from a blank agent.' } }) }),
      );
      await page.getByPlaceholder('An agent that…').fill(DESCRIPTION);
      await page.keyboard.press('Enter');
      await page.getByTestId('builder-unavailable').waitFor({ timeout: 30_000 });
      const blank = await page.getByTestId('builder-unavailable').getByRole('link', { name: 'Start a blank agent' }).getAttribute('href');
      check('7 when the drafter does not answer, the page says so and links a blank agent', blank === '/build/agents?create=1', { blank });

      // A viewer may not create agents: the no-permission page, and no draft is asked for.
      const viewer = await consoleSignIn(browser, consoleUrl, VIEWER, PASSWORD, errors);
      let asked = 0;
      viewer.on('request', (r) => r.url().endsWith('/v1/agents/spec/draft') && asked++);
      await viewer.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await viewer.getByTestId('query-forbidden').waitFor({ timeout: 60_000 });
      check('2 a viewer sees the no-permission page and no draft is requested', asked === 0 && (await viewer.getByTestId('builder-start').count()) === 0, { asked });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: 'services/agents-service/tests/fixtures/chat-builder-fake-openai' },
);

finish();
