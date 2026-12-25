import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { documentCore } from './document-core.ts';

const base = { status: 'indexed', error: null, errorClass: null, held: undefined, excludedBy: undefined, duplicateOf: null, versionStatus: 'current', supersededBy: undefined } as const;

// The sheet and the full page both draw their notices and their access sentence from this one model, so one document
// reads the same in either.
test('a document that failed to read says why in plain words and offers a retry', () => {
  const core = documentCore({ ...base, status: 'failed', error: 'The file is password protected.', errorClass: 'parse' });
  assert.deepEqual(core.notices.map((n) => [n.kind, n.title, n.retry]), [['failed', 'The file is password protected.', true]]);
  assert.match(core.notices[0].body, /Parse error\. .*sync the source/);
});

test('a file with no text that could be read is labelled no readable text, never a parse error', () => {
  const core = documentCore({ ...base, status: 'failed', error: '1 page has no text that could be read. Upload a PDF with selectable text, or the original document.', errorClass: 'no_text' });
  assert.match(core.notices[0].body, /^No readable text\. /);
  assert.doesNotMatch(core.notices[0].body, /Parse/);
});

test('a document that read fine has no notice and no retry', () => {
  assert.deepEqual(documentCore(base).notices, []);
});

test('a document whose newest version is not indexed names the version that still answers, after the failure if there is one', () => {
  const kinds = (item: Parameters<typeof documentCore>[0]) => documentCore(item).notices.map((n) => [n.kind, n.title]);
  assert.deepEqual(kinds({ ...base, status: 'processing', answeringVersion: 'v1' }), [['answering', 'Version 1 still answers']]);
  const failed = { ...base, status: 'failed', error: 'The file is password protected.', errorClass: 'parse' } as const;
  assert.deepEqual(kinds({ ...failed, answeringVersion: 'v1' }), [['failed', 'The file is password protected.'], ['answering', 'Version 1 still answers']]);
  // No earlier version answers: a first version still being read, or one that failed.
  assert.deepEqual(kinds({ ...base, status: 'processing' }), []);
  assert.deepEqual(kinds(failed), [['failed', 'The file is password protected.']]);
});

test('a document that is gone, not yours or failed to load says one plain sentence each, never the server text', () => {
  const gone = documentCore.refusal(404);
  const denied = documentCore.refusal(403);
  const failed = documentCore.refusal(500);
  assert.equal(new Set([gone, denied, failed]).size, 3);
  assert.match(gone, /not found.*deleted.*another team/);
  assert.match(denied, /do not have access.*switch to that team/);
  assert.match(failed, /Try again/);
  for (const said of [gone, denied, failed]) assert.doesNotMatch(said, /\bitem\b|Traceback/i);
  assert.match(documentCore.refusal(404, 'knowledge base'), /This knowledge base was not found/);
});


const DECK = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
const slides = (count: number, paged = true, mimeType: string | null = DECK, renditionId: string | null = null) => ({
  paged,
  mimeType,
  renditionId,
  pages: Array.from({ length: count }, (_, i) => ({ number: i + 1, readBy: 'text', warnings: [] })),
});

// The stepper turns the text's own pages. It waited for a converter to draw the file as a PDF, so a deck on a system
// with none showed its slides' text with no way to reach the second slide.
test('a deck with no page converter steps through its slides', () => {
  assert.equal(documentCore.stepPages(slides(12)), 12);
});

// The reader marks an item paged unless it says otherwise, so a long text file can arrive paged with many "pages" that are
// only cut points. The stepper is for items whose pages come from the source: a PDF, a deck, or a Word file the converter
// drew into pages.
test('a long plain text item has no stepper, though it arrives marked paged', () => {
  assert.equal(documentCore.stepPages(slides(30, true, 'text/plain')), 0);
  assert.equal(documentCore.stepPages(slides(30, true, 'text/markdown')), 0);
  assert.equal(documentCore.stepPages(slides(30, true, null)), 0);
  assert.equal(documentCore.stepPages(slides(30, true, 'application/pdf')), 30);
  assert.equal(documentCore.stepPages(slides(8, true, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'ren_1')), 8);
  assert.equal(documentCore.stepPages(slides(8, true, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')), 0);
});

test('text that is not read page by page has no stepper', () => {
  assert.equal(documentCore.stepPages(slides(1, false)), 0);
  assert.equal(documentCore.stepPages(undefined), 0);
});


test('a claim opens the paragraph holding its words, and waits for its page rather than pick one from the page before', () => {
  const page2 = [{ id: 'p2.m0', text: 'Replay after an  outage is tested\nevery quarter.' }];
  assert.deepEqual(documentCore.claimTarget(page2, 'replay after an outage is tested every quarter', true), { state: 'wait' });
  assert.deepEqual(documentCore.claimTarget(page2, 'replay after an outage is tested every quarter', false), { state: 'found', id: 'p2.m0' });
  assert.deepEqual(documentCore.claimTarget(page2, 'words the page does not hold', false), { state: 'none' });
});

test('a superseded version says which version replaced it and that only dated questions find it', () => {
  const core = documentCore({ ...base, versionStatus: 'superseded', supersededBy: 'v3' });
  assert.deepEqual(core.notices.map((n) => [n.kind, n.title, n.retry]), [['superseded', 'Superseded by v3', false]]);
  assert.match(core.notices[0].body, /as of a date/);
});

// Two lists of the types that are drawn (this one and the file viewer's) disagreed once text, markdown and CSV drew: the
// document page said "no preview" beside a preview. The viewer's list is the only one.
test('the knowledge model keeps no list of drawn types of its own', () => {
  assert.equal('drawn' in documentCore, false);
  assert.equal('undrawn' in documentCore, false);
});

// The sheet used to start on Content and let an effect move it to Passages. With the file's details already cached the
// original mounted shown on that first render and asked for its signed link before the switch, so a passage citation to a
// text file logged a download it never showed. The tab is decided while rendering instead.
test('a citation to a document that is not drawn as pages starts on Passages, a page of a drawn one on Content', () => {
  assert.equal(documentCore.startTab({ citedPiece: 4 }), 'pieces');
  assert.equal(documentCore.startTab({ page: 2 }), 'pieces');
  assert.equal(documentCore.startTab({ page: 3, atPage: 3 }), 'content');
  assert.equal(documentCore.startTab({ citedPiece: 4, atPage: 6 }), 'content');
  assert.equal(documentCore.startTab({}), 'content');
});

test('the document sheet works out its starting tab while rendering, never in an effect after the first render', () => {
  const sheet = readFileSync(fileURLToPath(new URL('./document-sheet.tsx', import.meta.url)), 'utf8');
  assert.match(sheet, /documentCore\.startTab\(/);
  assert.doesNotMatch(sheet, /const \[tab, setTab\] = React\.useState/);
  assert.doesNotMatch(sheet, /setTab\(atPage/);
});
