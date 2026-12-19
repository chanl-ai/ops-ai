import assert from 'node:assert/strict';
import { test } from 'node:test';

/**
 * What the file Text tab draws from the reading route (GET /v1/documents/readings/{fileId}): each page's Markdown
 * with how the page was read, and the states the tab has instead of pages. `lib/reading-pages.ts` holds the mapping so
 * it can be tested without rendering; today components/files/file-text.tsx (FileTextPages) draws the layout's blocks and
 * never reads the route's `pages[].markdown` or `readingTier`. The module is loaded by a name held in a variable so this
 * file type-checks before the module exists; the failure is then the missing module, and once it exists the assertions
 * below are what fail until the mapping is right.
 */
type Page = { number: number; reader: 'model' | 'text' | 'ocr' | null; markdown: string | null; missed: string | null };
type View = {
  /** not-read: no extraction has read this file; withheld: the team sees personal data masked; ready: pages below. */
  state: 'not-read' | 'withheld' | 'ready';
  reason?: string;
  pages: Page[];
};
type ReadingPages = { readingPages(reading: unknown): View };
const load = async (): Promise<ReadingPages> => {
  const specifier = './reading-pages.ts';
  return (await import(specifier)) as ReadingPages;
};

// A scan of four pages: the vision model read 1, page 2 came from the text layer, the model was cut off on page 3 so OCR
// read it, and page 4 was never read (past the vision limit, with no text layer or OCR to fall back on).
const READING = {
  fileId: 'file_scan',
  status: 'done',
  pagesTotal: 4,
  pages: [
    { number: 1, markdown: '# Statement\n\nOpening balance 1,204.55' },
    { number: 2, markdown: '<!-- read: text layer -->\nPage two as the file holds it' },
    { number: 3 },
    { number: 4 },
  ],
  readingTier: {
    used: 'accurate',
    pages: [
      { page: 1, reader: 'model' },
      { page: 2, reader: 'text' },
      { page: 3, reader: 'ocr', missed: 'reply_cut_off' },
    ],
  },
};

test('each page shows its own Markdown, how it was read, and every page up to the total is listed', async () => {
  const { readingPages } = await load();
  const view = readingPages(READING);
  assert.equal(view.state, 'ready');
  assert.deepEqual(
    view.pages.map((p) => [p.number, p.reader, p.markdown, p.missed]),
    [
      [1, 'model', '# Statement\n\nOpening balance 1,204.55', null],
      // The text-layer marker names the reader; it is never content.
      [2, 'text', 'Page two as the file holds it', null],
      [3, 'ocr', null, 'reply_cut_off'],
      [4, null, null, null],
    ],
  );
  // Matched by the page's number: fetching page 3 alone gives page 3's text, never page 2's.
  const only = readingPages({ ...READING, pages: [{ number: 3, markdown: 'Third page' }] });
  assert.deepEqual(only.pages.find((p) => p.number === 3)?.markdown, 'Third page');
});

test('a file no extraction read, and a team that sees personal data masked, get a state in place of pages', async () => {
  const { readingPages } = await load();
  assert.equal(readingPages({ fileId: 'file_scan', status: 'none', pagesTotal: null, pagesDone: 0 }).state, 'not-read');
  // Done, with a text layer, but no extraction kept Markdown for it: the route sends pages with no Markdown and no tier.
  assert.equal(readingPages({ fileId: 'file_scan', status: 'done', pagesTotal: 1, pages: [{ number: 1, text: 'raw' }] }).state, 'not-read');
  const withheld = readingPages({ ...READING, pages: [{ number: 1 }, { number: 2 }, { number: 3 }, { number: 4 }], markdownWithheld: 'Your team masks personal data, so page text is not shown.' });
  assert.equal(withheld.state, 'withheld');
  assert.equal(withheld.reason, 'Your team masks personal data, so page text is not shown.');
  assert.ok(withheld.pages.every((p) => p.markdown === null), 'no Markdown comes through a withheld reading');
});
