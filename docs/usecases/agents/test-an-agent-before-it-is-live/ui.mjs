// uc-247 test an agent before it is live, ui layer: docs/usecases/agents/test-an-agent-before-it-is-live/page.md.
// James asks Branch Concierge a question in its page's test panel and the test stays out of his conversations. Ravi, a
// viewer, is offered no message box. Wire Fraud Sentinel's Show steps says what the agent did: the write that paused, the
// knowledge cited, and that a plain reply called no tools. At 400 px Test brings the panel into view. Platform sign-in,
// scripted model; every record is made and read through the console.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD } from '../../lib/workflow_ui.mjs';

const RAVI = 'r.menon@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const QUESTION = `How do I open a joint account? (${TAG})`;
const CHAT = `Where is my nearest branch? (${TAG})`;

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await james.goto(`${consoleUrl}/agents/ag_branch`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const panel = james.getByTestId('agent-test-panel');
      await panel.waitFor({ timeout: 120_000 });
      const noRunAs = (await james.getByText('Run as', { exact: true }).count()) === 0;
      await panel.getByRole('textbox').first().fill(QUESTION);
      await panel.getByRole('button', { name: 'Send', exact: true }).click();
      const asked = await panel.getByText(QUESTION).first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      // The reply is the assistant's message after the question; the scripted model answers every question.
      const replied = await james
        .waitForFunction((q) => {
          const text = document.querySelector('[data-testid="agent-test-panel"]')?.textContent ?? '';
          const at = text.indexOf(q);
          return at >= 0 && text.slice(at + q.length).trim().length > 10;
        }, QUESTION, { timeout: 90_000 })
        .then(() => true, () => false);
      check('1 James asks in the test panel, which offers no Run as, and the question and its reply show', noRunAs && asked && replied, { noRunAs, asked, replied });

      // An ordinary chat as well, so an empty list cannot pass for one that leaves tests out.
      await james.goto(`${consoleUrl}/chat?agent=ag_branch`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const chatBox = james.getByRole('textbox', { name: /Message|Ask/ }).first();
      await chatBox.waitFor({ timeout: 60_000 });
      await chatBox.fill(CHAT);
      const answered = james.waitForResponse((r) => r.request().method() === 'POST' && /\/chat\/threads\/[^/]+\/messages$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
      await james.locator('button[aria-label="Send"]').first().click();
      await answered;
      await james.goto(`${consoleUrl}/chat/conversations`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const chatListed = await james.locator('main').getByText(CHAT).first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const testListed = (await james.locator('main').innerText().catch(() => '')).includes(QUESTION);
      check('4 his conversations list the chat and leave the test out', chatListed && !testListed, { chatListed, testListed });

      // The panel shows to everyone; only someone who may test gets its message box, and the server refuses the rest.
      const ravi = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
      await ravi.goto(`${consoleUrl}/agents/ag_branch`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const raviPanel = ravi.getByTestId('agent-test-panel');
      const told = await raviPanel.getByText('You can read this agent but not run tests on it.').waitFor({ timeout: 120_000 }).then(() => true, () => false);
      const boxes = await raviPanel.getByLabel('Message').count();
      check('2 Ravi, a viewer, is told he cannot run tests and gets no message box', told && boxes === 0, { told, boxes });

      // Each case starts a new test: a thread paused on an approval takes no new message.
      await james.goto(`${consoleUrl}/agents/ag_fraud`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByTestId('test-agent-button').click({ timeout: 120_000 });
      const fraud = james.getByTestId('agent-test-panel');
      const why = async (text) => {
        if (await fraud.getByTestId('new-test').isVisible()) await fraud.getByTestId('new-test').click();
        await fraud.getByLabel('Message').fill(text);
        await fraud.locator('button[aria-label="Send"]').click();
        // The submit button reads Stop while the reply streams; the reply has ended when it is gone.
        await fraud.locator('button[aria-label="Stop"]').waitFor({ timeout: 10_000 }).catch(() => undefined);
        await fraud.locator('button[aria-label="Stop"]').waitFor({ state: 'detached', timeout: 120_000 });
        await fraud.getByTestId('show-steps-toggle').last().click();
        const steps = fraud.getByTestId('test-steps').last();
        await steps.waitFor({ timeout: 60_000 });
        return steps;
      };
      const wire = await why('Place a 24-hour hold on wire W-88213');
      const tools = await wire.getByTestId('test-step-tools').innerText();
      const paused = await wire.getByTestId('test-would-pause').innerText().catch(() => '');
      const limit = await why('What is the daily wire limit?');
      const knowledge = await limit.getByTestId('test-step-knowledge').innerText();
      const hello = await why('Hello');
      const none = await hello.getByTestId('test-step-tools').innerText();
      const gates = await hello.getByTestId('test-step-pause').innerText();
      check(
        '6 Show steps says the write stopped for a review, the answer cited its passages, and a plain reply called no tools',
        /place_wire_hold/.test(tools) && /stopped for a review/.test(tools) && /Waiting on|for /.test(paused) &&
          /Cited \d+ passage/.test(knowledge) && /Searched /.test(knowledge) &&
          /Called no tools/.test(none) && /lookup_account/.test(none) && /Did not pause this time/.test(gates) && /place_wire_hold/.test(gates),
        { tools, paused, knowledge, none, gates },
      );

      // At phone width the columns stack; Test in the header brings the panel into view, ready to type.
      await james.setViewportSize({ width: 400, height: 860 });
      await james.evaluate(() => window.scrollTo(0, 0));
      await james.getByTestId('test-agent-button').click({ timeout: 30_000 });
      await james.waitForTimeout(800);
      const at = await fraud.boundingBox();
      const editable = await fraud.getByLabel('Message').isEditable();
      const kept = (await fraud.getByText('Hello').count()) > 0;
      check('7 at 400 px Test brings the panel into view with its message box ready, and the test is still there', !!at && at.y < 860 && at.y + 40 > 0 && editable && kept, { at, editable, kept });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
