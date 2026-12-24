// uc-kb-1 a sync survives a stopped server, ui layer: docs/usecases/kb-service/a-sync-survives-a-stopped-worker.md,
// step 8, a Viewer reads the same Runs as the builder and has no control that starts or cancels one.
// TODO manual: step 5, a run waiting behind another reads as queued (which run waits cannot be held from the console).
// TODO manual: step 6, a run between tries shows its try and the next one (needs the files service stopped).
// TODO manual: step 7, a run that failed for good shows the failed label and reason (no deterministic way to fail one).
import { check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PEOPLE, addKnowledgeBase, madeThings, signInAs } from '@ops-ai/usecase-runner/steps';

const RAVI = 'r.menon@harborpine.example';
const STAMP = Date.now().toString(36);
const CONTROLS = /Cancel run|Retry failed items|Full resync|Sync now/;

await withUiStack(
  async (consoleUrl) => {
    const made = madeThings();
    const james = await signInAs(PEOPLE.james);
    const browser = await chromium.launch();
    const errors = [];
    try {
      const { sourceId } = await addKnowledgeBase(james, {
        name: `Branch policies ${STAMP}`,
        owner: PEOPLE.james,
        items: [{ name: 'cash-limits', title: 'Cash limits', text: 'A teller holds at most 5000 dollars.' }],
        made,
      });
      let run = await james.raw.kb.sources_sync({ path: { source_id: sourceId }, body: { full: true } });
      for (let i = 0; i < 120 && ['queued', 'running'].includes(run.status); i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        run = await james.raw.kb.sources_get_run({ path: { run_id: run.id } });
      }
      check('setup: the sync run ended success', run.status === 'success', run.status);

      const address = `${consoleUrl}/data/sources/${sourceId}?tab=history&run=${run.id}`;
      const read = async (email) => {
        const page = await consoleSignIn(browser, consoleUrl, email, PASSWORD, errors);
        await page.goto(address, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('run-sheet').getByTestId('run-log').or(page.getByTestId('run-sheet').getByText('Nothing logged.')).first().waitFor({ timeout: 60_000 });
        return page;
      };
      const builder = await read(PEOPLE.james);
      const lines = await builder.getByTestId('run-sheet').innerText();
      const viewer = await read(RAVI);
      await shootBothWidths(viewer, 'kb-service', 'uc-kb-1-viewer-run', async () => {
        const sheet = viewer.getByTestId('run-sheet');
        await sheet.waitFor({ timeout: 60_000 });
        const theirs = await sheet.innerText();
        const width = viewer.viewportSize().width;
        const fits = await viewer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
        const offered = await viewer.getByRole('button', { name: CONTROLS }).allInnerTexts();
        check(`8 at ${width} the viewer reads the run as Done with nothing clipped`, theirs.includes('Done') && /trigger/i.test(theirs) && lines.includes('Done') && fits, { theirs: theirs.slice(0, 300), fits });
        check(`8 at ${width} the viewer is offered no control that starts or cancels a run`, offered.length === 0, offered);
      });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
      await made.cleanUp();
    }
  },
  { platform: true, demo: true },
);

finish();
