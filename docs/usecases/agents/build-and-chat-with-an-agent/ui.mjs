// uc-018 ui layer: docs/usecases/agents/build-and-chat-with-an-agent/page.md, check 7. A builder makes an agent in the
// console, grants it a tool from the picker, requests its publish and chats with it in Chat. Everything is made and read
// through the console on the scripted model; no service is called from here.
import { check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { chooseMatchedTool, openToolsPicker, searchMatchedTool } from '../../lib/tools_picker.mjs';

const NAME = `Payee Checker ${Math.random().toString(36).slice(2, 6)}`;

await withUiStack(async (consoleUrl) => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));

    await page.goto(`${consoleUrl}/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByRole('button', { name: 'New agent' }).first().click({ timeout: 120_000 });
    const dialog = page.getByRole('dialog', { name: 'New agent' });
    await dialog.getByLabel('Name').fill(NAME);
    await dialog.getByLabel('Role').fill('Checks new payees');
    // The Model list is the set publish accepts, so the choice made here cannot be refused at publish.
    await dialog.getByRole('combobox', { name: 'Model' }).click();
    const offered = await page.getByRole('option').allInnerTexts();
    await page.keyboard.press('Escape');
    await dialog.getByTestId('new-agent-submit').click();
    await page.waitForURL(/\/agents\/[^/?#]+(\/[a-z-]+)?([?#]|$)/, { timeout: 60_000 });
    const agentId = /\/agents\/([^/?#]+)/.exec(new URL(page.url()).pathname)?.[1];
    const title = await page.getByTestId('page-title-input').first().inputValue({ timeout: 30_000 }).catch(() => '');
    check('7 a new agent opens as a draft named as typed, with a model list to choose from', offered.length > 0 && title === NAME, { offered, title });

    // Grant the tool from the picker; the draft saves itself, with no Save dialog.
    await openToolsPicker(page);
    const match = await searchMatchedTool(page, 'lookup_account', 'lookup_account');
    await chooseMatchedTool(page, match);
    const savedGrant = await page.locator('[data-testid="save-state"][data-state="saved"]').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const held = await page.getByTestId('agent-tools-rows').innerText().catch(() => '');

    await page.getByTestId('request-agent-publish').click();
    const publish = page.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
    await publish.getByLabel('What changed').fill('First publish');
    await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
    await page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${agentId}/publish-requests`), { timeout: 60_000 });
    await page.reload({ waitUntil: 'networkidle' });
    const requestGone = (await page.getByTestId('request-agent-publish').count()) === 0;

    // A published agent is talked to in Chat; the reply shows the granted tool ran.
    await page.goto(`${consoleUrl}/chat?agent=${agentId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    const box = page.getByLabel('Message');
    await box.waitFor({ timeout: 120_000 });
    await box.fill('Look up account CHQ-2219');
    await page.getByRole('button', { name: 'Send' }).click();
    const ran = await page.getByText(/lookup[_ ]account/i).first().waitFor({ timeout: 120_000 }).then(() => true, () => false);
    check(
      '7 the granted tool saves into the draft, the publish is requested, and the published agent answers in Chat having run it',
      savedGrant && /1 of 1 tool/.test(held) && requestGone && ran && errors.length === 0,
      { savedGrant, held: held.slice(0, 120), requestGone, ran, errors },
    );
  } finally {
    await browser.close();
  }
});

finish();
