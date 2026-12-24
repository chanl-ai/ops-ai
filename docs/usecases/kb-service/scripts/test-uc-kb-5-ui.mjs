// uc-kb-5 work a knowledge base's unanswered questions, ui layer:
// docs/usecases/kb-service/work-a-bases-unanswered-questions.md, steps 1, 3 and 6 on the base's Changes tab: the fix
// list, its Test sheet, assign and mark solved, and its loading, empty and failing states. No model is called.
import { check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PEOPLE, addKnowledgeBase, madeThings, signInAs } from '@ops-ai/usecase-runner/steps';

const STAMP = Date.now().toString(36);
const MISS = 'Can I pay a mortgage in bitcoin?';
const EMPTY = 'No questions to fix yet';
const questionsRead = (url) => url.pathname.endsWith('/unanswered');

await withUiStack(
  async (consoleUrl) => {
    const made = madeThings();
    const james = await signInAs(PEOPLE.james);
    const browser = await chromium.launch();
    const errors = [];
    try {
      const { kbId } = await addKnowledgeBase(james, {
        name: `Payment pages ${STAMP}`,
        owner: PEOPLE.james,
        items: [{ name: 'wire-fees', title: 'Wire fees', text: 'An outgoing domestic wire costs 25 dollars.' }],
        made,
      });
      await james.raw.kb.knowledge_bases_update({ path: { kb_id: kbId }, body: { retrieval: { searchMode: 'keyword' } } });

      let admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
      const open = async () => {
        await admin.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=changes`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await admin.getByTestId('view-tab-questions').click();
      };
      const drawn = (locator) => locator.first().waitFor({ timeout: 45_000 }).then(() => true, () => false);
      const fits = () => admin.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

      await open();
      check('6 with nothing asked the list says there are no questions to fix', await drawn(admin.getByText(EMPTY)), 'empty');

      for (let i = 0; i < 2; i += 1) await james.knowledge.search({ kbIds: [kbId], question: MISS });
      const [question] = (await james.raw.kb.knowledge_bases_list_unanswered({ path: { kb_id: kbId }, query: { status: ['open'] } })).data;
      await open();
      const row = admin.getByTestId(`question-row-${question.id}`);
      await row.waitFor({ timeout: 45_000 });
      await shootBothWidths(admin, 'kb-service', 'uc-kb-5-open', async () => {
        await drawn(admin.getByText(MISS));
        const list = await row.innerText();
        check(`1 and 6 at ${admin.viewportSize().width}: one open question, asked twice, with no asker named`, list.includes(MISS) && /\b2\b/.test(list) && !list.includes(PEOPLE.james) && (await fits()), list.slice(0, 600));
      });
      await admin.setViewportSize({ width: 1440, height: 1000 });

      const act = async (name) => {
        await row.getByRole('button', { name: 'Open menu' }).click();
        await admin.getByRole('menuitem', { name, exact: true }).click();
      };
      await act('Test');
      const sheet = admin.getByTestId('kb-test-sheet');
      await sheet.waitFor({ timeout: 30_000 });
      const asked = await sheet.getByRole('textbox').last().inputValue();
      check('3 Test opens the Test sheet with the question already typed', asked === MISS, asked);
      await admin.keyboard.press('Escape');
      await sheet.waitFor({ state: 'hidden', timeout: 30_000 });

      await admin.getByTestId(`assign-question-${question.id}`).click();
      await admin.locator('#question-pick').click();
      await admin.getByPlaceholder('Search people…').fill('Richardson');
      await admin.getByRole('option', { name: /richardson/i }).first().click();
      await admin.getByTestId('confirm-question-pick').click();
      check('3 the question shows the person it was assigned to', await drawn(row.getByText(/richardson/i)), 'assignee');

      await act('Mark solved');
      await admin.getByTestId('confirm-question-pick').click();
      const emptied = await drawn(admin.getByText(EMPTY));
      await admin.getByTestId('view-tab-solved').click();
      const solved = await drawn(row);
      check('3 marked solved, it leaves Open and is listed under Solved', emptied && solved, { emptied, solved });

      // The list's own read is held back, then cut, at the network: nothing is answered in the service's place.
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
        await admin.setViewportSize({ width, height });
        const slow = async (route) => {
          await new Promise((r) => setTimeout(r, 5000));
          await route.continue().catch(() => undefined);
        };
        await admin.route(questionsRead, slow);
        await open();
        const loading = await drawn(admin.locator('.animate-pulse'));
        const early = await admin.getByText(EMPTY).count();
        check(`6 at ${width}: while the list is loading it shows a placeholder, not the empty wording`, loading && early === 0, { loading, early });
        admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
        await admin.setViewportSize({ width, height });
        await admin.route(questionsRead, (route) => route.abort());
        await open();
        const failed = await drawn(admin.getByText('Couldn’t load questions to fix'));
        check(`6 at ${width}: a list that cannot be read says so and offers Try again`, failed && (await drawn(admin.getByRole('button', { name: 'Try again' }))) && (await fits()), { failed });
      }
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
      await made.cleanUp();
    }
  },
  { platform: true, demo: true },
);

finish();
