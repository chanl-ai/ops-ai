import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { CSV_ROW_CAP, MARKDOWN_CAP, TEXT_CAP, canPreview, capRows, capText, drawsAsMarkdown, extensionOf, noPreviewReason, parseCsv, previewKind, wantsPreviewBytes } from './document-preview.ts';

const WORD = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const DECK = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
const SHEET = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

// One list decides what every surface draws, so a type added here shows on Files, in chat, in the read check and in the
// Knowledge sheet at once. A text, markdown or CSV file used to open as a blank pane with a note that its text was shown.
test('every type a person uploads is drawn as what it is, and only an unknown one is not drawn', () => {
  assert.equal(previewKind('application/pdf', 'rates.pdf'), 'pages');
  assert.equal(previewKind('image/png', 'scan.png'), 'image');
  assert.equal(previewKind('text/plain', 'notes.txt'), 'text');
  assert.equal(previewKind('text/markdown', 'readme.md'), 'markdown');
  assert.equal(previewKind('text/csv', 'rates.csv'), 'csv');
  assert.equal(previewKind('application/vnd.ms-excel', 'rates.csv'), 'csv');
  // A browser or a source that does not know the type sends a generic one; the name is then the only hint.
  assert.equal(previewKind('application/octet-stream', 'notes.md'), 'markdown');
  assert.equal(previewKind('', 'notes.TXT'), 'text');
  // HTML is read as text, never framed or parsed.
  assert.equal(previewKind('text/html', 'page.html'), 'text');
  assert.equal(previewKind('application/json', 'run.json'), 'text');
  assert.equal(previewKind(WORD, 'policy.docx'), 'none');
  assert.equal(previewKind('application/octet-stream', 'archive.xyz'), 'none');
  assert.equal(canPreview('text/plain', 'notes.txt'), true);
  assert.equal(canPreview(SHEET, 'book.xlsx'), false);
});

// A title such as "Q3 v1.2 final" has a dot but no extension; reading "2 final" as one named the file ".2 final" and
// sent it down the extension fallbacks.
test('a name takes an extension only when what follows the last dot is letters and digits', () => {
  assert.equal(extensionOf('Q3 v1.2 final'), '');
  assert.equal(extensionOf('notes.md'), 'md');
  assert.equal(extensionOf('Report.PDF'), 'pdf');
  assert.equal(extensionOf('archive.tar.gz'), 'gz');
  assert.equal(extensionOf('.env'), '');
  assert.equal(extensionOf('trailing.'), '');
  assert.equal(extensionOf('v1.2 draft.txt'), 'txt');
  assert.equal(previewKind('application/octet-stream', 'Q3 v1.2 final'), 'none');
  assert.equal(noPreviewReason('application/octet-stream', 'Q3 v1.2 final'), 'No preview for this kind of file. Download it to open it.');
});

// Parsing markdown into elements on the page is the costly step, and the whole-file read cap is a million characters, so
// a file past this size is drawn as plain text, which stays one text node.
test('a 1 MB markdown file is drawn as plain text and a short one as markdown', () => {
  assert.equal(drawsAsMarkdown('markdown', 'a'.repeat(1_000_000)), false);
  assert.equal(drawsAsMarkdown('markdown', 'a'.repeat(MARKDOWN_CAP + 1)), false);
  assert.equal(drawsAsMarkdown('markdown', 'a'.repeat(MARKDOWN_CAP)), true);
  assert.equal(drawsAsMarkdown('markdown', '# Title'), true);
  assert.equal(drawsAsMarkdown('text', '# Title'), false);
  const view = readFileSync(fileURLToPath(new URL('./document-text-view.tsx', import.meta.url)), 'utf8');
  assert.match(view, /drawsAsMarkdown\(kind, doc\.text\)/);
});

test('a file with no preview says so in one sentence naming its type and offers the download', () => {
  assert.equal(noPreviewReason('application/octet-stream', 'archive.xyz'), 'No preview for .xyz files. Download it to open it.');
  assert.equal(noPreviewReason(WORD, 'policy.docx'), 'No preview for .docx files. Download it to open it.');
  // Without a name the type still says which kind of file it is.
  assert.equal(noPreviewReason(DECK), 'No preview for .pptx files. Download it to open it.');
  assert.equal(noPreviewReason(SHEET), 'No preview for .xlsx files. Download it to open it.');
  assert.equal(noPreviewReason('application/octet-stream'), 'No preview for this kind of file. Download it to open it.');
  for (const said of [noPreviewReason(WORD, 'a.docx'), noPreviewReason('application/octet-stream')]) assert.doesNotMatch(said, /Its text is shown|application\//);
});

// A table reader that splits on commas puts half of "Smith, Jane" in the next column.
test('a CSV with a quoted comma, a quoted line break, a doubled quote and a byte-order mark reads as the person wrote it', () => {
  const rows = parseCsv('﻿name,note\r\n"Smith, Jane","line one\nline two"\r\nLee,"said ""hi"""\r\n');
  assert.deepEqual(rows, [
    ['name', 'note'],
    ['Smith, Jane', 'line one\nline two'],
    ['Lee', 'said "hi"'],
  ]);
  assert.deepEqual(parseCsv(''), []);
  assert.deepEqual(parseCsv('a,b'), [['a', 'b']]);
});

test('a 3 MB text file draws its first million characters and says the rest is in the download', () => {
  const big = 'a'.repeat(3_000_000);
  const cut = capText(big);
  assert.equal(cut.text.length, TEXT_CAP);
  assert.equal(cut.truncated, true);
  assert.deepEqual(capText('short'), { text: 'short', truncated: false });
});

test('a 5000-row CSV draws its first rows under the header and counts the rest only when the whole file was read', () => {
  const rows = [['id', 'amount'], ...Array.from({ length: 5000 }, (_, i) => [String(i), '10'])];
  const whole = capRows(rows, true);
  assert.deepEqual(whole.header, ['id', 'amount']);
  assert.equal(whole.rows.length, CSV_ROW_CAP);
  assert.equal(whole.total, 5000);
  assert.equal(whole.more, true);
  // The text was cut at the cap, so the count of rows in the file is not known and is not shown.
  assert.equal(capRows(rows, false).total, null);
  assert.equal(capRows(rows.slice(0, 4), true).more, false);
});

// Each preview asks for a signed link that is logged, so none is asked for before the viewer is on screen, and none for a
// file the scan has not cleared or a type that is not drawn.
test('bytes are asked for only by a viewer that is shown, for a scanned file of a type that is drawn', () => {
  assert.equal(wantsPreviewBytes({ scan: 'clean', kind: 'text', shown: true }), true);
  assert.equal(wantsPreviewBytes({ scan: 'clean', kind: 'text', shown: false }), false);
  assert.equal(wantsPreviewBytes({ scan: 'pending', kind: 'pages', shown: true }), false);
  assert.equal(wantsPreviewBytes({ scan: 'infected', kind: 'image', shown: true }), false);
  assert.equal(wantsPreviewBytes({ scan: 'clean', kind: 'none', shown: true }), false);
});

// The scan gate lives in FileViewer. The chat viewer widget draws a stored file, so it goes through FileViewer: handing the
// bytes to DocumentViewer directly would draw a file that is still being scanned, or that did not pass.
test('the chat viewer widget draws a stored file through FileViewer, which holds the scan gate', () => {
  const widget = readFileSync(fileURLToPath(new URL('../chat/widgets/kind-view.tsx', import.meta.url)), 'utf8');
  assert.match(widget, /from '@\/components\/files\/file-viewer'/);
  assert.doesNotMatch(widget, /DocumentViewer/);
  assert.equal(wantsPreviewBytes({ scan: 'pending', kind: 'pages', shown: true }), false);
});
