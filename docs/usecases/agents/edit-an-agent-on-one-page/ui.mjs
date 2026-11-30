// uc-948 ui layer: docs/usecases/agents/edit-an-agent-on-one-page/page.md, checks 5 and 6. A builder makes an agent and
// writes its brief on the agent's page, reads the prompt it makes, sends it for review and takes it back; a viewer
// reads the same page and changes nothing; a member who only chats is told it is not theirs. Everything is made and
// read through the console, as the demo's people, at 1440 and 390 wide.
import { check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const RAVI = 'r.menon@harborpine.example';
const LENA = 'l.brandt@harborpine.example';
const NAME = `Dispute desk ${Math.random().toString(36).slice(2, 6)}`;

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    const open = async (email, width = 1440) => {
      const page = await (await browser.newContext({ viewport: { width, height: width === 1440 ? 1000 : 844 } })).newPage();
      page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      return page;
    };
    const sideways = (page) => page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    const saved = (page) => page.locator('[data-testid="save-state"]').filter({ hasText: 'Saved' }).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const write = async (page, group, text) => {
      await page.getByRole('group', { name: group }).first().click();
      await page.keyboard.type(text);
    };

    const james = await open(JAMES);
    await james.goto(`${consoleUrl}/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await james.getByRole('button', { name: 'New agent' }).first().click({ timeout: 120_000 });
    const dialog = james.getByRole('dialog', { name: 'New agent' });
    await dialog.getByLabel('Name').fill(NAME);
    await dialog.getByLabel('Role').fill('Answers cardholders about disputes');
    await dialog.getByTestId('new-agent-submit').click();
    await james.waitForURL(/\/agents\/[^/]+(\/[a-z-]+)?([?#]|$)/, { timeout: 60_000 });
    const agentUrl = `${consoleUrl}${/\/(?:build\/)?agents\/[^/?#]+/.exec(new URL(james.url()).pathname)[0]}`;
    await james.getByTestId('agent-brief').waitFor({ timeout: 60_000 });

    // The brief is written where it is read: Job, How to answer and Never on the page itself.
    await write(james, 'Job', 'Answers cardholders about disputes.');
    await write(james, 'How to answer', 'Keep answers short and say what you checked.');
    await james.getByTestId('brief-add-brief.never').click();
    await write(james, /^Never/, 'Promise a refund before the review');
    const autosaved = await saved(james);

    const brief = await james.getByTestId('agent-brief').innerText();
    const text = (await james.locator('main').innerText()).replace(/\s+/g, ' ');
    await james.getByTestId('agent-view-prompt').click();
    const prompt = james.getByRole('dialog');
    await prompt.waitFor({ timeout: 10_000 });
    await james.waitForTimeout(1500);
    const boxes = await prompt.locator('textarea, pre, code').evaluateAll((els) => els.map((e) => ('value' in e ? e.value : e.innerText) ?? ''));
    const shown = `${await prompt.innerText().catch(() => '')} ${boxes.join(' ')}`.replace(/\s+/g, ' ');
    const editable = await prompt.locator('textarea:not([readonly]), [contenteditable="true"], input:not([readonly])').count();
    const lastBand = shown.lastIndexOf('# Never');
    await james.keyboard.press('Escape');
    const order = await james.getByTestId('page-header').locator('button, [data-testid="save-state"]').evaluateAll((els) => els.map((e) => (e.getAttribute('data-testid') === 'save-state' ? 'state' : (e.getAttribute('aria-label') || e.innerText || '').trim())).filter(Boolean));
    const at = ['state', 'Save', 'Test', 'Publish'].map((w) => order.indexOf(w));
    check(
      '5 the page reads as five bands with no identity box, saves as it is typed, shows a read-only prompt with Never last, and keeps one header order',
      autosaved && ['Job', 'How to answer', 'Hand off when', 'Examples', 'Never'].every((h) => brief.includes(h)) && !/Identity/.test(text) && !/Success/.test(brief) && editable === 0 && lastBand >= 0 && shown.indexOf('# ', lastBand + 2) === -1 && at.every((i) => i >= 0) && at.every((v, k) => k === 0 || v > at[k - 1]),
      { autosaved, brief: brief.slice(0, 200), editable, tail: shown.slice(-160), order },
    );

    // A version sent for review is read, not edited: its requester takes it back and may send it again.
    await james.getByTestId('request-agent-publish').click();
    const publish = james.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
    await publish.getByLabel('What changed').fill('First publish');
    await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
    const waiting = await james.getByTestId('agent-publish-in-review').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
    await james.getByRole('button', { name: /^Withdraw/ }).click({ timeout: 30_000 });
    const withdrawn = await james.getByTestId('agent-locked-send-again').waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const stillOpen = await james.getByTestId('agent-publish-in-review').count();

    const ravi = await open(RAVI);
    await ravi.goto(agentUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await ravi.getByTestId('read-only-notice').waitFor({ timeout: 60_000 }).catch(() => undefined);
    const names = await ravi.locator('header button').evaluateAll((els) => els.map((e) => (e.innerText || '').trim()));
    const lena = await open(LENA);
    await lena.goto(agentUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await lena.getByTestId('page-header').waitFor({ timeout: 30_000 }).catch(() => undefined);
    const refused = /don’t have access here/.test(await lena.locator('main').innerText());
    check(
      '6 a version sent for review can be taken back and sent again, a viewer reads the page with no Save and no Test, and a member who only chats is told it is not theirs',
      waiting && withdrawn && stillOpen === 0 && (await ravi.getByTestId('read-only-notice').count()) === 1 && !names.includes('Save') && !names.includes('Test') && refused,
      { waiting, withdrawn, stillOpen, names, refused },
    );

    // The same page at 390 wide does not scroll sideways and logs no error.
    const narrow = await open(JAMES, 390);
    await narrow.goto(agentUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await narrow.getByTestId('agent-brief').waitFor({ timeout: 60_000 });
    check('5 the page at 390 wide does not scroll sideways and no page logs an error', !(await sideways(narrow)) && !(await sideways(ravi)) && errors.length === 0, { errors });
    await browser.close();
  },
  { platform: true, demo: true },
);

finish();
