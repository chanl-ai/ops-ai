// uc-kb-2 keep a document's trust current, ui layer: docs/usecases/kb-service/keep-a-document-trusted.md, steps 1 and
// 3 to 6 and 8: the document's trust actions, banner and badges, as Admin and as Viewer. Step 2's agent answer is
// read as the search an agent makes; no model decides an outcome.
import { check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PEOPLE, addKnowledgeBase, madeThings, signInAs } from '@ops-ai/usecase-runner/steps';

const RAVI = 'r.menon@harborpine.example';
const STAMP = Date.now().toString(36);
const NOTE = 'The fee changed in November.';
const QUESTION = 'outgoing domestic wire costs';
const day = (offset) => new Date(Date.now() + offset * 86_400_000).toISOString().slice(0, 10);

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
      const listed = await james.raw.kb.knowledge_bases_list_documents({ path: { kb_id: kbId } });
      const item = listed.data[0].id;
      const cited = async () => (await james.knowledge.search({ kbIds: [kbId], question: QUESTION })).passages.some((p) => p.title === 'Wire fees');
      const address = `${consoleUrl}/data/knowledge/documents/${item}`;
      const open = async (page) => {
        await page.goto(address, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('document-verify').or(page.getByTestId('document-flag')).or(page.getByTestId('document-retired')).first().waitFor({ timeout: 90_000 });
      };
      const badges = (page) => page.getByTestId('document-badges').first();
      const shows = (page, text) => badges(page).getByText(text).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);

      const admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
      await open(admin);
      await admin.getByTestId('document-verify').click();
      await admin.locator('#verify-until').fill(day(90));
      await admin.getByTestId('document-verify-confirm').click();
      check('1 Admin verifies with a review date and the document shows Verified and the date', (await shows(admin, 'Verified')) && (await shows(admin, /Review due/)), await badges(admin).innerText());

      const viewer = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
      await open(viewer);
      // Edits sit in the More menu, so it is opened before they are counted.
      if (await viewer.getByTestId('document-more').count()) await viewer.getByTestId('document-more').click();
      const editing = (await viewer.getByTestId('document-verify').count()) + (await viewer.getByTestId('document-mark-outdated').count()) + (await viewer.getByTestId('document-retire').count());
      await viewer.keyboard.press('Escape');
      await viewer.getByTestId('document-flag').click();
      await viewer.locator('#flag-outdated').check();
      await viewer.locator('#flag-note').fill(NOTE);
      await viewer.getByTestId('document-flag-confirm').click();
      const asked = await shows(viewer, 'Check requested');
      const again = await viewer.getByTestId('document-flag').isDisabled();
      check('3 a Viewer flags it: Check requested, no second flag, no editor controls, and it is still cited', asked && again && editing === 0 && (await cited()), { asked, again, editing });

      await admin.goto(`${consoleUrl}/data/knowledge/${kbId}?tab=documents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await admin.getByTestId('view-tab-needs_check').click();
      const inView = await admin.getByRole('row', { name: /Wire fees/ }).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await open(admin);
      const flags = await admin.getByTestId('document-flags').innerText();
      check('4 Needs my check lists it and the document shows the flag with its note', inView && flags.includes(NOTE), { inView, flags });

      await admin.getByTestId('document-more').click();
      await admin.getByTestId('document-mark-outdated').click();
      await admin.getByRole('button', { name: 'Mark outdated', exact: true }).last().click();
      const banner = await admin.getByTestId('document-outdated').waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('5 marked outdated, the banner says so and search no longer cites it', banner && !(await cited()), { banner });

      // The console has no control that only clears the mark, and Verify takes today onward: both are set up here.
      await james.raw.kb.items_clear_outdated({ path: { item_id: item } });
      for (const flag of (await james.raw.kb.items_get({ path: { item_id: item } })).openFlags) {
        await james.raw.kb.items_settle_flag({ path: { flag_id: flag.id }, body: { status: 'resolved' } });
      }
      await james.raw.kb.items_set_review_by({ path: { item_id: item }, body: { reviewDue: day(-1) } });

      for (const [who, page] of [['admin', admin], ['viewer', viewer]]) {
        await open(page);
        await shootBothWidths(page, 'kb-service', `uc-kb-2-${who}`, async () => {
          const expired = (await shows(page, 'Verification expired')) && (await shows(page, 'Stale: review overdue'));
          const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
          check(`6 and 8: ${who} at ${page.viewportSize().width} reads Verification expired, review overdue, with nothing clipped`, expired && fits, { expired, fits });
        });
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
