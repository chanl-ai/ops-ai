// uc-kb-3 clean up a knowledge base's documents, ui layer: docs/usecases/kb-service/clean-up-a-bases-documents.md,
// steps 2, 3, 6, 7 and 8 on the base's Documents tab: set an owner, retire and restore in bulk, export a view, and
// what a Viewer is offered. No model is called.
import { readFileSync } from 'node:fs';
import { check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PEOPLE, addKnowledgeBase, madeThings, signInAs } from '@ops-ai/usecase-runner/steps';

const RAVI = 'r.menon@harborpine.example';
const STAMP = Date.now().toString(36);

await withUiStack(
  async (consoleUrl) => {
    const made = madeThings();
    const james = await signInAs(PEOPLE.james);
    const browser = await chromium.launch();
    const errors = [];
    try {
      const { kbId } = await addKnowledgeBase(james, {
        name: `Branch pages ${STAMP}`,
        owner: PEOPLE.james,
        items: [
          { name: 'wire-fees', title: 'Wire fees', text: 'An outgoing domestic wire costs 25 dollars.' },
          { name: 'card-limits', title: 'Card limits', text: 'A debit card withdraws 500 dollars a day.' },
          { name: 'branch-hours', title: 'Branch hours', text: 'Branches open at nine on weekdays.' },
        ],
        made,
      });
      const documents = async (query = {}) => (await james.raw.kb.knowledge_bases_list_documents({ path: { kb_id: kbId }, query })).data;
      const titles = (rows) => rows.map((d) => d.title).sort().join(', ');
      const address = `${consoleUrl}/data/knowledge/${kbId}?tab=documents`;
      const view = async (page, id) => {
        await page.goto(address, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId(`view-tab-${id}`).click();
      };
      const row = (page, title) => page.getByRole('row', { name: new RegExp(title) });
      const drawn = (locator) => locator.first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const gone = (locator) => locator.first().waitFor({ state: 'detached', timeout: 30_000 }).then(() => true, () => false);
      const pick = async (page) => {
        for (const title of ['Wire fees', 'Card limits']) await page.getByRole('checkbox', { name: `Select ${title}` }).click();
      };

      const admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
      await view(admin, 'retired');
      check('6 before anything is retired the Retired view says there are no retired documents', await drawn(admin.getByText('No retired documents')), 'empty');

      await view(admin, 'all');
      await pick(admin);
      await admin.getByRole('button', { name: 'Set document owner' }).click();
      await admin.locator('#bulk-field').click();
      const option = admin.getByRole('option').first();
      const owner = (await option.innerText()).trim();
      await option.click();
      await admin.getByRole('button', { name: 'Set owner', exact: true }).click();
      await drawn(admin.getByText('2 given an owner'));
      const owned = (await documents()).filter((d) => d.title !== 'Branch hours');
      check('2 the owner picked for two documents is on both', owned.length === 2 && owned.every((d) => d.owner && owner.includes(d.owner)), { owner, owned: owned.map((d) => d.owner) });

      await view(admin, 'all');
      await pick(admin);
      await admin.getByRole('button', { name: 'Retire documents' }).click();
      await admin.getByRole('button', { name: 'Retire', exact: true }).last().click();
      const left = await gone(row(admin, 'Wire fees'));
      await view(admin, 'retired');
      const there = (await drawn(row(admin, 'Wire fees'))) && (await drawn(row(admin, 'Card limits')));
      check('3 two retired documents leave All documents and are listed under Retired', left && there && titles(await documents()) === 'Branch hours', { left, there, listed: titles(await documents()) });

      const [download] = await Promise.all([admin.waitForEvent('download', { timeout: 60_000 }), admin.getByTestId('documents-export').click()]);
      const csv = readFileSync(await download.path(), 'utf8');
      check('7 the export from the Retired view holds those rows only', csv.includes('Wire fees') && csv.includes('Card limits') && !csv.includes('Branch hours'), csv.slice(0, 400));

      const before = admin.viewportSize();
      await admin.setViewportSize({ width: 390, height: 844 });
      await view(admin, 'all');
      await drawn(admin.getByTestId('data-table-search'));
      const boxes = async (locator) => (await Promise.all((await locator.all()).map((one) => one.boundingBox()))).filter(Boolean);
      const [search] = await boxes(admin.getByTestId('data-table-search'));
      const list = admin.getByTestId('data-table-container');
      const filters = await boxes(list.getByRole('button', { name: /^(Type|Status|Source|Collection)/ }));
      const buttons = await boxes(admin.getByTestId('documents-export'));
      const over = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
      const covered = buttons.some((b) => filters.some((f) => over(b, f)));
      check('9 at 390 the search box is at least 200 wide and no button covers a filter', (search?.width ?? 0) >= 200 && filters.length > 0 && buttons.length > 0 && !covered, { search: search?.width, filters: filters.length, buttons: buttons.length, covered });
      await admin.setViewportSize(before);

      const viewer = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
      await view(viewer, 'retired');
      await shootBothWidths(viewer, 'kb-service', 'uc-kb-3-viewer-retired', async () => {
        const reads = (await drawn(viewer.getByText('Wire fees'))) && (await drawn(viewer.getByText('Card limits')));
        const offered = (await viewer.getByRole('checkbox', { name: /^Select / }).count()) + (await viewer.getByRole('button', { name: /Retire|Restore/ }).count());
        const fits = await viewer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
        check(`8 at ${viewer.viewportSize().width} the Viewer reads the Retired view and can neither select, retire nor restore`, reads && offered === 0 && fits, { reads, offered, fits });
      });

      await view(admin, 'retired');
      await pick(admin);
      await admin.getByRole('button', { name: 'Restore documents' }).click();
      await admin.getByRole('button', { name: 'Restore', exact: true }).last().click();
      const emptied = await drawn(admin.getByText('No retired documents'));
      check('6 restored in bulk, both are back and Retired is empty', emptied && titles(await documents()) === 'Branch hours, Card limits, Wire fees', { emptied, listed: titles(await documents()) });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
      await made.cleanUp();
    }
  },
  { platform: true, demo: true },
);

finish();
