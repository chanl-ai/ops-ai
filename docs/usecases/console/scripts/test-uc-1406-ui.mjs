// uc-1406 the skill editor saves a field when it is left and a change after an idle moment, ui layer:
// docs/usecases/console/skill-editor-saves-by-itself.md. One builder edits one skill of the script's own, which is never
// published, on the script's own stack or on staging (uiTarget, every name prefixed and cleaned up).
import { check, chromium, consoleSignIn, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';
import { step, until } from '../../lib/workflow_editor.mjs';

const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });

try {
await withUiStack(
  async (consoleUrl) => {
    const J = await T.headers();
    const made = await fetch(`${T.agents}/v1/skills`, { method: 'POST', headers: J, body: JSON.stringify({ name: T.name('Autosave walk (uc-1406)', 'label'), useWhen: 'Never, it is a walk.', instructions: 'Say it plainly.' }) });
    const skill = (await made.json().catch(() => ({}))).data;
    if (made.status !== 201) throw new Error(`setup: making the skill answered ${made.status}`);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, T.email, T.password, errors);
      const saved = () => page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
      // The use-when text of every save the page sent and the service answered.
      const sent = [];
      page.on('response', (r) => r.request().method() === 'PUT' && r.url() === `${T.agents}/v1/skills/${skill.id}/draft` && sent.push(r.request().postData() ?? ''));
      const useWhen = page.getByTestId('skill-use-when');
      const typeAtEnd = async (text) => {
        await useWhen.click();
        await page.keyboard.press('End');
        await page.keyboard.type(text);
      };
      // Read back through the API: what is stored, not only what was sent.
      const stored = async () => {
        const read = (await (await fetch(`${T.agents}/v1/skills/${skill.id}`, { headers: J })).json()).data;
        return read?.content?.useWhen ?? read?.useWhen ?? '';
      };

      await step('1 a field is saved the moment it is left', async () => {
        await page.goto(`${consoleUrl}/build/skills/${skill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await useWhen.waitFor({ timeout: 120_000 });
        await saved();
        await typeAtEnd(' blurred');
        await useWhen.blur();
        const onBlur = await until(async () => sent.some((b) => b.includes(' blurred')), 'the save after the field was left', 1500).then(() => true, () => false);
        await saved();
        const kept = await stored();
        check('1 a field is saved the moment it is left', onBlur && kept.includes(' blurred'), { onBlur, sent: sent.length, kept });
      });

      await step('2 a change in a field nobody leaves is saved after 3 seconds, and nothing goes before', async () => {
        const before = sent.length;
        await typeAtEnd(' idle');
        // Well inside the 3 s wait the field has been neither left nor idle long enough: nothing goes.
        await page.waitForTimeout(1200);
        const early = sent.length - before;
        const onIdle = await until(async () => sent.slice(before).some((b) => b.includes(' idle')), 'the save after 3 s', 8_000).then(() => true, () => false);
        const kept = await stored();
        check('2 a change in a field nobody leaves is saved after 3 seconds, and nothing goes before', early === 0 && onIdle && kept.includes(' blurred') && kept.includes(' idle'), { early, onIdle, sent: sent.length, kept });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
} finally {
  // Runs whether the checks passed or not: deletes everything the run's prefix made.
  T.cleanUp();
}

finish();
