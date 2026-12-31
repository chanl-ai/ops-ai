// uc-1340 a reply that changes nothing says so, ui layer: docs/usecases/agents-service/a-reply-that-changes-nothing-says.md.
// James chooses a line of a new document and asks for a change; the scripted model answers in words, so the document
// keeps its revision and the console says under the reply that it did not change. Platform sign-in, fake model.
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD } from '../../lib/workflow_ui.mjs';

const LINE = 'Call the customer within two days.';
const SAYS = 'No change made to the document';

// The scripted model's answers, in words only, so the document is never changed. A reply about a chosen part that
// changes nothing is asked for once more, so that second ask needs the answer too.
const rules = mkdtempSync(join(tmpdir(), 'uc-1340-'));
writeFileSync(join(rules, 'script.json'), JSON.stringify({ rules: [{ when: 'UC1340-PLAIN', text: 'Here is a plain answer.' }, { when: 'UC1340-KEEP', text: 'That line already says it.' }, { when: 'No document was changed', text: 'That line already says it.' }] }));

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    let page;
    let failed = false;
    const holds = (ok) => ((failed ||= !ok), ok);
    const shoot = async () => page?.screenshot({ path: join(evidenceDir('uc-1340'), 'failed.png'), fullPage: true }).catch(() => undefined);
    try {
      page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await page.goto(`${consoleUrl}/work/library`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: /^New( document)?$/ }).first().click({ timeout: 120_000 });
      // New opens on the templates where the team has them.
      await page.getByRole('dialog').waitFor({ timeout: 60_000 });
      // While the templates load the dialog offers Blank; for a team with none the whole list then goes.
      await page.getByRole('status', { name: 'Loading templates' }).waitFor({ state: 'hidden', timeout: 60_000 });
      const blank = page.getByTestId('template-blank');
      if (await blank.count()) await blank.click();
      await page.getByTestId('document-title').fill('Follow up note');
      await page.getByTestId('document-create').click();
      const editor = page.getByTestId('document-text');
      await editor.click({ timeout: 60_000 });
      await page.keyboard.type(LINE);
      await page.keyboard.press('Home');
      await page.keyboard.press('Shift+End');

      await page.getByTestId('document-bar-ask').click();
      await page.getByTestId('document-ask-text').fill('UC1340-KEEP keep the two days');
      await page.getByTestId('document-ask-send').click();
      const line = page.getByTestId('reply-document-unchanged');
      // A reply has Copy once it is settled, which is also when its line may show: count only after that.
      const copy = page.getByRole('button', { name: 'Copy', exact: true });
      await copy.first().waitFor({ state: 'attached', timeout: 120_000 });
      await line.waitFor({ timeout: 60_000 });
      check('1 a reply that changed nothing says so', holds((await line.count()) === 1 && (await line.innerText()).includes(SAYS)), { lines: await line.count() });
      const reply = await page.getByText('That line already says it.').first().innerText();
      const doc = await page.getByTestId('document').first().innerText();
      check('2 the line is outside the reply text and the document keeps its line', holds(!reply.includes(SAYS) && doc.includes(LINE)), { reply, doc });

      await page.reload({ waitUntil: 'domcontentloaded' });
      await line.waitFor({ timeout: 60_000 });
      check('3 the line is there after a reload', holds((await line.count()) === 1), { lines: await line.count() });

      const box = page.getByRole('textbox', { name: 'Message' });
      await box.fill('UC1340-PLAIN what is this about?');
      await box.press('Enter');
      await page.getByText('Here is a plain answer.').waitFor({ timeout: 120_000 });
      await copy.nth(1).waitFor({ state: 'attached', timeout: 120_000 });
      check('4 a message about no chosen part has no line', holds((await line.count()) === 1), { lines: await line.count() });

      check('no page errors', holds(errors.length === 0), errors);
      if (failed) await shoot();
    } catch (error) {
      await shoot();
      throw error;
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true, fakeModelRules: rules },
);

finish();
