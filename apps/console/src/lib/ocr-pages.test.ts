import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ocrPages } from './ocr-pages.ts';

const said = (page: number) => `Page ${page} was read by OCR, so its text may hold misread characters.`;

test('the pages the warnings name as read by OCR come back once each, in page order', () => {
  assert.deepEqual(ocrPages([said(3), said(2), said(3)]), [2, 3]);
});

test('a read with no warnings, or none about OCR, names no page', () => {
  assert.deepEqual(ocrPages(undefined), []);
  assert.deepEqual(ocrPages(null), []);
  assert.deepEqual(ocrPages(['The file had 12 pages, 2 read.', 'Page 4 was not read.']), []);
});
