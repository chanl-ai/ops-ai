// uc-1342 start a document from a template, ui layer: docs/usecases/files-service/start-a-document-from-a-template.md.
// Priya loads the templates into team_ops (step 1), then James presses New, finds the first template chosen with its pages
// beside the list, and makes a document from one (steps 11 to 13, and the note's place of step 18). It lands beside its
// chat, where "Fill it in" starts the message, and "N left" fills several values as one save. The document is then saved
// as a template and New opens with it (steps 21 and 22). He saves it once more over that template, renames it and
// deletes it (steps 23 to 25). The document is downloaded for Word and for PowerPoint (step 26). At 1440 and 390 wide.
// Platform sign-in, fake model.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { check, chromium, consoleSignIn, evidenceDir, FILES_PORT, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { as, JAMES, PASSWORD, PRIYA } from '../../lib/workflow_ui.mjs';

const MADE = /\/chat\?document=fil_[\w-]+/;

/** Whether the note stands straight under the cover, on its page: offsets, so a page drawn small reads the same. */
const noteUnderCover = (root) =>
  root.evaluate((el) => {
    const note = el.querySelector('[data-cover] + [data-cover-note]');
    if (!note) return { under: false, gap: null };
    const cover = note.previousElementSibling;
    const gap = note.offsetTop - cover.offsetTop - cover.offsetHeight;
    return { under: gap < 80, gap };
  });

/** A phone draws no sheets, so there the note is under the cover when it is the very next thing after it. */
const noteNextToCover = (root) =>
  root.evaluate((el) => {
    const next = el.querySelector('[data-cover]')?.nextElementSibling;
    return { under: !!next?.textContent.includes('This text is a starting point'), next: next?.textContent.slice(0, 60) ?? null };
  });

await withUiStack(
  async (consoleUrl) => {
    const folder = new URL('../../../../scripts/sample-team/templates/', import.meta.url);
    // The two this walk uses: the list is by name, and the walk starts from the first.
    const templates = ['loan-proposal.json', 'monthly-report.json'].map((name) => JSON.parse(readFileSync(new URL(name, folder), 'utf8')));
    const loaded = await fetch(`http://127.0.0.1:${FILES_PORT}/v1/files/written/templates/import`, {
      method: 'POST',
      headers: await as(PRIYA),
      body: JSON.stringify({ templates }),
    });
    if (!loaded.ok) throw new Error(`loading the templates: ${loaded.status}`);
    const browser = await chromium.launch();
    const errors = [];
    let page;
    let failed = false;
    const holds = (ok) => ((failed ||= !ok), ok);
    const shoot = async (name) => page?.screenshot({ path: join(evidenceDir('uc-1342'), `${name}.png`) }).catch(() => undefined);
    try {
      page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      for (const width of [1440, 390]) {
        const narrow = width === 390;
        await page.setViewportSize({ width, height: 900 });
        const press = async () => {
          await page.goto(`${consoleUrl}/work/library`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await page.getByRole('button', { name: /^New( document)?$/ }).first().click({ timeout: 120_000 });
        };
        const open = async () => {
          await press();
          await page.getByRole('radio', { checked: true }).waitFor({ timeout: 60_000 });
        };
        // By the row's name: its little page holds the document's own words, which another template can share.
        const row = (name) =>
          page.getByRole('radiogroup', { name: 'Templates' }).locator('label', { has: page.getByRole('radio', { name: new RegExp(`^${name}`) }) });
        const shown = page.getByTestId('template-pages');
        const toPages = async () => {
          if (narrow) await page.getByTestId('template-next').click();
          await shown.getByTestId('document-text').waitFor({ timeout: 60_000 });
        };
        const heading = () => shown.getByRole('heading', { name: 'Your business today', includeHidden: true });
        const sideways = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        // A made document opens beside its chat; a phone has the chat first and the document a press away.
        const toDocument = async () => {
          if (narrow) await page.getByTestId('home-document-open').click({ timeout: 60_000 });
          await page.getByTestId('document-text').waitFor({ timeout: 60_000 });
        };

        await open();
        const first = await row('Loan proposal').getByRole('radio').isChecked();
        await toPages();
        await shown.locator('[data-cover-note]').waitFor({ timeout: 60_000 });
        check(`11 New opens with the loan proposal chosen and its pages shown (${width})`, holds(first), { first });
        const inPreview = await noteUnderCover(shown);
        check(`18 in the small pages the note stands under the cover (${width})`, holds(inPreview.under), inPreview);
        check(`11 the dialog does not scroll sideways (${width})`, holds((await sideways()) <= 0), { over: await sideways() });
        await shoot(`pages-${width}`);

        // Another template shows its own pages and title, and can be used.
        if (narrow) await page.getByRole('button', { name: 'All templates' }).click();
        await row('Monthly report').click();
        await toPages();
        const title = await page.getByTestId('template-title').inputValue();
        check(`11 the monthly report shows its own title and pages (${width})`, holds(title === 'Monthly report' && (await shown.innerText()).includes('Monthly report')), { title });
        await page.getByTestId('template-use').click();
        await page.waitForURL(MADE, { timeout: 60_000 });
        await page.getByRole('dialog').waitFor({ state: 'hidden', timeout: 60_000 });
        await toDocument();
        const report = await page.getByTestId('document-text').innerText({ timeout: 60_000 });
        check(`12 Use template lands beside the chat, with the document and its note (${width})`, holds(report.includes('This text is a starting point')), { url: page.url() });

        await open();
        await toPages();
        const had = await heading().count();
        // The ticks stand behind "Sections"; Escape shuts them and leaves the dialog.
        const sections = page.getByTestId('template-sections');
        const closed = await page.getByRole('checkbox').count();
        await sections.click();
        const history = page.getByRole('checkbox', { name: 'Your business today' });
        await history.waitFor({ timeout: 60_000 });
        check(`12 the sections to tick stand behind one button (${width})`, holds(closed === 0), { closed });
        await history.click();
        await shown.getByTestId('document-text').waitFor();
        const without = await heading().count();
        await history.click();
        await shown.getByTestId('document-text').waitFor();
        check(`12 an unticked passage takes its page with it (${width})`, holds(had === 1 && without === 0 && (await heading().count()) === 1), { had, without });
        await page.getByRole('checkbox', { name: /^Security/ }).click();
        await page.keyboard.press('Escape');

        // The first answer to the press is lost after the service made the document.
        const sent = [];
        let composed = 0;
        const counted = (request) => void (request.url().endsWith('/compose') && composed++);
        page.on('request', counted);
        const creates = (url) => url.pathname.endsWith('/v1/files/written');
        await page.route(creates, async (route) => {
          const request = route.request();
          if (request.method() !== 'POST') return route.continue();
          sent.push(`${request.headers()['idempotency-key']} ${request.postData()}`);
          if (sent.length > 1) return route.continue();
          await route.fetch();
          return route.abort();
        });
        const before = errors.length;
        await page.getByTestId('template-use').click();
        await page.getByText('The document could not be made').waitFor({ timeout: 60_000 });
        errors.splice(before);
        await page.getByTestId('template-use').click();
        await page.waitForURL(MADE, { timeout: 60_000 });
        check(`12 pressing again after a lost answer composes nothing more and sends the same request (${width})`, holds(composed === 1 && sent.length === 2 && sent[0] === sent[1]), { composed, sent: sent.length });
        page.off('request', counted);
        await page.unroute(creates);

        await page.getByRole('dialog').waitFor({ state: 'hidden', timeout: 60_000 });
        // "Fill it in" starts the message and sends nothing. A send here would be a paid call, so none goes out.
        const posted = [];
        const posts = (request) => void (request.method() === 'POST' && posted.push(new URL(request.url()).pathname));
        const fill = page.getByTestId('home-document-fill');
        await fill.waitFor({ timeout: 60_000 });
        page.on('request', posts);
        await fill.click();
        const box = page.locator('textarea');
        await page.waitForTimeout(1000);
        const typed = { value: await box.inputValue(), focused: await box.evaluate((el) => el === document.activeElement), posted };
        check(`19 Fill it in starts the message and sends nothing (${width})`, holds(typed.value === 'Here are the details: ' && typed.focused && !posted.length), typed);
        page.off('request', posts);
        await box.fill('');

        await toDocument();
        if (!narrow) await page.locator('[data-testid="document-text"] [data-cover-note]').waitFor({ timeout: 60_000 }).catch(() => undefined);
        const made = await (narrow ? noteNextToCover : noteUnderCover)(page.getByTestId('document-text'));
        check(`18 in the made document the note stands under the cover (${width})`, holds(made.under), made);
        check(`12 the document does not scroll sideways (${width})`, holds((await sideways()) <= 0), { over: await sideways() });
        await shoot(`document-${width}`);

        // Download asks which program the file is for; each file arrives under the document's name.
        for (const [form, starts] of [['docx', 'word/document.xml'], ['pptx', 'ppt/presentation.xml']]) {
          await page.getByTestId('document-download').click();
          const [file] = await Promise.all([page.waitForEvent('download', { timeout: 90_000 }), page.getByTestId(`document-download-${form}`).click()]);
          const name = file.suggestedFilename();
          const holdsPart = readFileSync(await file.path()).includes(starts);
          check(`26 Download gives the ${form} file (${width})`, holds(name === `Loan proposal.${form}` && holdsPart), { name, holdsPart });
          await page.waitForFunction(() => document.querySelector('[data-testid="document-download"]')?.getAttribute('aria-busy') !== 'true');
        }

        // "N left" is one form: Enter goes on to the next field, and one Save writes what is filled, with one Undo.
        const count = page.getByTestId('document-to-fill');
        const left = async () => Number.parseInt((await count.innerText()).trim(), 10);
        const before2 = await left();
        await count.click();
        const sheet = page.getByTestId('fill-sheet');
        const fields = sheet.locator('input[data-fill][type="text"]');
        await fields.first().fill('12');
        await fields.first().press('Enter');
        const onward = await sheet.evaluate((el) => {
          const all = [...el.querySelectorAll('[data-fill]')];
          const from = all.findIndex((f) => f.matches('input[type="text"]'));
          return all.indexOf(document.activeElement) === from + 1;
        });
        await fields.nth(1).fill('24');
        const saves = [];
        const saved = (request) => void (request.url().endsWith('/edits') && saves.push(request.postDataJSON().ops.map((o) => o.op)));
        page.on('request', saved);
        await page.getByTestId('fill-save').click();
        await sheet.waitFor({ state: 'hidden', timeout: 60_000 });
        await page.waitForTimeout(1000);
        const after = await left();
        check(`20 two values filled in the form are one save and the count drops by two (${width})`, holds(onward && saves.length === 1 && saves[0].join() === 'setField,setField' && after === before2 - 2), { onward, saves, before: before2, after });
        await shoot(`filled-${width}`);
        await page.locator('[data-sonner-toast]').getByRole('button', { name: 'Undo' }).click();
        await page.waitForTimeout(2000);
        const undone = await left();
        check(`20 one Undo takes both back (${width})`, holds(undone === before2 && saves.length === 2), { undone, before: before2, saves });
        page.off('request', saved);

        // A fact's value typed by hand is named before the template is saved, and Show selects it on the page.
        await count.click();
        await fields.first().fill('4711');
        await page.getByTestId('fill-save').click();
        await sheet.waitFor({ state: 'hidden', timeout: 60_000 });
        const heading2 = page.getByTestId('document-text').getByRole('heading', { name: 'Your business today', includeHidden: true });
        // Right of its last word, on its own line: a heading that starts a page has that page's header inside its box, and
        // End scrolls on a Mac where it moves the caret elsewhere.
        const box2 = await heading2.boundingBox();
        await heading2.click({ position: { x: box2.width - 8, y: box2.height - 10 } });
        await page.keyboard.type(' 4711');
        const saveAs = async (name) => {
          await page.getByTestId('document-more').click();
          await page.getByTestId('document-save-as-template').click();
          await page.getByTestId('template-left-out').getByText('4711').waitFor({ timeout: 60_000 });
          await page.getByTestId('template-name').fill(name);
          await page.getByTestId('save-template').click();
        };
        const name = `Shop loan ${width} ${Date.now()}`;
        const healthy2 = errors.length;
        await saveAs(name);
        await page.getByTestId('save-template-typed').waitFor({ timeout: 60_000 });
        await shoot(`save-as-${width}`);
        await page.getByTestId('save-template-show').first().click();
        await page.getByRole('dialog').waitFor({ state: 'hidden', timeout: 60_000 });
        const marked = await page.evaluate(() => getSelection().toString());
        check(`21 a value still typed is named, and Show selects it (${width})`, holds(marked === '4711'), { marked });
        // Saved anyway under a name the team has: it offers to replace that one, and another name goes through.
        await saveAs('Loan proposal');
        await page.getByTestId('save-template-typed').waitFor({ timeout: 60_000 });
        await page.getByTestId('save-template').click();
        const held = page.getByTestId('save-template-held');
        await held.waitFor({ timeout: 60_000 });
        await held.getByText('lets people choose its sections').waitFor({ timeout: 60_000 });
        const offered = [await held.innerText(), await page.getByTestId('save-template').innerText()];
        check(`22 a name the team has offers to replace that template (${width})`, holds(offered[0].includes('Loan proposal already exists') && offered[1] === 'Replace'), { offered });
        await shoot(`replace-${width}`);
        await page.getByTestId('template-name').fill(name);
        const freed = await page.getByTestId('save-template').innerText();
        await page.getByTestId('save-template').click();
        await page.locator('[data-sonner-toast]', { hasText: 'Saved as the template' }).waitFor({ timeout: 60_000 });
        // The same document once more under the same name takes the place of the template just made.
        await saveAs(name);
        await page.getByTestId('save-template-typed').waitFor({ timeout: 60_000 });
        await page.getByTestId('save-template').click();
        await held.waitFor({ timeout: 60_000 });
        await page.getByTestId('save-template').click();
        await page.locator('[data-sonner-toast]', { hasText: 'Replaced the template' }).getByRole('button', { name: 'See it' }).click({ timeout: 60_000 });
        errors.splice(healthy2);
        await row(name).waitFor({ timeout: 60_000 });
        const mine = await row(name).getByRole('radio').isChecked();
        const same = await row(name).count();
        check(`23 Replace leaves one template of that name (${width})`, holds(same === 1 && freed !== 'Replace'), { same, freed });
        await toPages();
        const pages = await shown.innerText();
        check(`22 See it opens New with the template chosen and its pages (${width})`, holds(mine && pages.includes('Your business today')), { mine });

        // Renamed from its row: a taken name stands at the field, and the new one shows in the list and as the title.
        if (narrow) await page.getByRole('button', { name: 'All templates' }).click();
        const healthy3 = errors.length;
        const act = async (of, what) => {
          await page.getByRole('button', { name: `Actions for ${of}` }).click();
          await page.getByTestId(`template-${what}`).click();
        };
        const renamed = name.replace('Shop loan', 'Shop offer');
        await act(name, 'rename');
        await page.getByTestId('rename-name').fill('Loan proposal');
        await page.getByTestId('rename-name').press('Enter');
        await page.getByText('A template with this name already exists').waitFor({ timeout: 60_000 });
        await shoot(`rename-${width}`);
        errors.splice(healthy3);
        await page.getByTestId('rename-name').fill(renamed);
        await page.getByTestId('rename-save').click();
        await page.getByTestId('rename-name').waitFor({ state: 'hidden', timeout: 60_000 });
        const moved = { chosen: await row(renamed).getByRole('radio').isChecked(), old: await row(name).count(), title: await page.getByTestId('template-title').inputValue(), made: MADE.test(page.url()) };
        check(`24 a rename shows in the list and as the title, and makes no document (${width})`, holds(moved.chosen && !moved.old && moved.title === renamed && !moved.made), moved);
        await act(renamed, 'delete');
        await page.getByTestId('delete-template-dialog').waitFor({ timeout: 60_000 });
        await shoot(`delete-${width}`);
        await page.getByTestId('delete-template-confirm-btn').click();
        await page.getByTestId('delete-template-dialog').waitFor({ state: 'hidden', timeout: 60_000 });
        await row(renamed).waitFor({ state: 'detached', timeout: 60_000 });
        const next = await row('Loan proposal').getByRole('radio').isChecked();
        await toPages();
        check(`25 a deleted template leaves the list and the first one is chosen (${width})`, holds(next), { next });
        await page.keyboard.press('Escape');
        await page.getByRole('dialog').waitFor({ state: 'hidden', timeout: 60_000 });
        check(`22 closing New cleans the address (${width})`, holds(!page.url().includes('create=')), { url: page.url() });

        const templates = (url) => url.pathname.endsWith('/v1/files/written/templates');
        await page.route(templates, (route) => route.abort());
        const healthy = errors.length;
        await press();
        await page.getByTestId('template-blank').click();
        if (narrow) await page.getByTestId('template-next').click();
        await page.getByTestId('document-title').fill('Site visit notes');
        check(`13 Blank works while the templates cannot be loaded (${width})`, holds(await page.getByTestId('document-create').isEnabled()), {});
        await page.unroute(templates);
        errors.splice(healthy);
      }
      check('no page errors', holds(errors.length === 0), errors);
      if (failed) await shoot('failed');
    } catch (error) {
      await shoot('failed');
      throw error;
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
