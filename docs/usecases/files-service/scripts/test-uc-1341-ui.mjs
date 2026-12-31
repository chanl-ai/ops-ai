// uc-1341 A box open on a document writes over nothing changed meanwhile, ui layer. Priya has a header box, the chart
// box, the picture box and the link box open while the same part is saved elsewhere: the header ends in a choice, and
// each dialog stays open, says so and leaves the other change stored. Platform sign-in; no model call.
import { join } from 'node:path';

import { FILES_PORT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PRIYA, as } from '../../lib/workflow_ui.mjs';

const written = `http://127.0.0.1:${FILES_PORT}/v1/files/written`;
const SHOTS = evidenceDir('1341', 'uc');
// The screen asks for what changed every 15 seconds.
const HEARD = 18_000;
const SAID = 'Changed elsewhere while this box was open';
const words = (t) => [[{ kind: 'text', text: t }]];

async function signIn(browser, consoleUrl) {
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  page.problems = [];
  page.on('pageerror', (e) => page.problems.push(`error ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Work email').fill(PRIYA);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

await withUiStack(
  async (consoleUrl) => {
    const headers = await as(PRIYA);
    const data = async (res) => {
      const body = await res.json();
      if (!res.ok) throw new Error(`setup: ${res.status} ${JSON.stringify(body).slice(0, 300)}`);
      return body.data;
    };
    const { id } = await data(
      await fetch(written, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          kind: 'document',
          title: 'Branch plan',
          pieces: [
            { kind: 'text', text: 'Read the [lending policy](https://a.test) first.' },
            { kind: 'chart', type: 'bar', categories: ['Q1', 'Q2'], series: [{ name: 'Loans', values: [4, 7] }], title: 'Volume' },
          ],
        }),
      }),
    );
    const get = async () => data(await fetch(`${written}/${id}`, { headers }));
    const piece = async (kind) => (await get()).pieces.find((p) => p.kind === kind);
    let sitting = 0;
    /** The other writer: one save on top of the newest revision. */
    const edit = async (op) => data(await fetch(`${written}/${id}/edits`, { method: 'POST', headers, body: JSON.stringify({ baseRevision: (await get()).revision, ops: [op], sittingId: `uc1341_${++sitting}` }) }));
    const replace = async (kind, change) => {
      const { id: part, sources, toConfirm, origin, ...was } = await piece(kind);
      await edit({ op: 'replace', id: part, piece: { ...was, ...change } });
    };
    await edit({ op: 'setPage', page: { header: { left: words('Start') } } });

    const browser = await chromium.launch();
    try {
      const page = await signIn(browser, consoleUrl);
      const text = page.getByTestId('document-text');
      const open = async () => {
        await page.goto(`${consoleUrl}/work/library/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await text.waitFor({ timeout: 60_000 });
        await page.waitForTimeout(2000);
      };

      await open();
      await page.locator('[data-zone][data-edge="header"][data-page="1"]').first().click();
      await page.getByTestId('zone-left').click();
      await edit({ op: 'setPage', page: { header: { left: words('Theirs') } } });
      await page.waitForTimeout(HEARD);
      await page.getByTestId('zone-left').click();
      await page.keyboard.press('ControlOrMeta+a');
      await page.keyboard.type('Mine');
      await page.waitForTimeout(4000);
      const header = JSON.stringify((await get()).page.header.left);
      const asked = await page.getByTestId('document-page-conflict').isVisible();
      await page.screenshot({ path: join(SHOTS, 'header.png') });
      check('1 typing on in a header box after another save asks which to keep, and writes over nothing', asked && header.includes('Theirs'), { asked, header });

      /** Opens a box, saves its part elsewhere, types and applies: the box says so, stays and the other save stands. */
      const overwritten = async ({ name, openBox, form, elsewhere, typeMine, save, stored, theirs }) => {
        await open();
        await openBox();
        await page.getByTestId(form).waitFor({ timeout: 10_000 });
        await elsewhere();
        await page.waitForTimeout(HEARD);
        const stayed = await page.getByTestId(form).isVisible();
        if (stayed) {
          await typeMine();
          await page.getByTestId(save).click();
          await page.waitForTimeout(3000);
        }
        const said = await page.getByRole('dialog').getByText(SAID).count();
        const now = await stored();
        await page.screenshot({ path: join(SHOTS, `${form}.png`) });
        check(name, stayed && said > 0 && (await page.getByTestId(form).isVisible()) && now.includes(theirs), { stayed, said, stored: now });
      };

      await overwritten({
        name: '2 the chart box stays open over a replaced chart, says so and writes over nothing',
        openBox: () => page.getByRole('button', { name: 'Edit chart' }).click(),
        form: 'chart-form',
        elsewhere: () => replace('chart', { series: [{ name: 'Loans', values: [11, 12] }] }),
        typeMine: () => page.getByTestId('chart-value-0-0').fill('99'),
        save: 'chart-save',
        stored: async () => JSON.stringify((await piece('chart')).series[0].values),
        theirs: '[11,12]',
      });

      await open();
      await page.evaluate(async () => {
        const canvas = new OffscreenCanvas(400, 240);
        canvas.getContext('2d').fillRect(0, 0, 200, 120);
        const clipboard = new DataTransfer();
        clipboard.items.add(new File([await canvas.convertToBlob({ type: 'image/png' })], 'image.png', { type: 'image/png' }));
        const element = document.querySelector('[data-testid="document-text"]');
        element.editor.chain().focus('end').run();
        element.dispatchEvent(new ClipboardEvent('paste', { clipboardData: clipboard, bubbles: true, cancelable: true }));
      });
      await page.getByTestId('document-picture-image').waitFor({ timeout: 40_000 });
      await page.waitForTimeout(4000);
      await overwritten({
        name: '3 the picture box stays open over a replaced picture, says so and writes over nothing',
        openBox: async () => {
          await page.getByTestId('document-picture-image').click();
          await page.getByRole('button', { name: 'Edit picture' }).click();
        },
        form: 'picture-form',
        elsewhere: () => replace('image', { alt: 'Their words' }),
        typeMine: () => page.getByTestId('picture-alt').fill('My words'),
        save: 'picture-save',
        stored: async () => (await piece('image')).alt,
        theirs: 'Their words',
      });

      await overwritten({
        name: '4 the link box over a link changed elsewhere says so and writes over nothing',
        openBox: async () => {
          await page.evaluate(() => {
            const { editor } = document.querySelector('[data-testid="document-text"]');
            let from = null;
            editor.state.doc.descendants((node, pos) => {
              if (from === null && node.isTextblock && node.textContent.includes('lending policy')) from = pos + 1 + node.textContent.indexOf('lending policy');
            });
            editor.chain().focus().setTextSelection({ from, to: from + 'lending policy'.length }).run();
          });
          await page.waitForTimeout(700);
          await page.keyboard.press('ControlOrMeta+Shift+K');
        },
        form: 'link-address',
        elsewhere: () => replace('text', { text: 'Read the [lending policy](https://b.test) first.' }),
        typeMine: () => page.getByTestId('link-address').fill('https://c.test'),
        save: 'link-save',
        stored: async () => (await piece('text')).text,
        theirs: 'b.test',
      });

      check('5 no page error through the four boxes', page.problems.length === 0, { problems: page.problems.slice(0, 3) });
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
