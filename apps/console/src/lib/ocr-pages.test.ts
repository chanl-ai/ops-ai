import assert from 'node:assert/strict';
import { test } from 'node:test';

import { layoutOcrPages, ocrPages } from './ocr-pages.ts';

// The mark sits on the text the tab shows, so it follows that text's own pages, not a later read of the file.
test('a shown page OCR read, alone or with the text layer, is marked; one read any other way is not', () => {
  const pages = [
    { number: 2, source: 'mixed' },
    { number: 1, source: 'ocr' },
    { number: 3, source: 'text' },
    { number: 4, source: 'model' },
    { number: 5, source: 'none' },
  ];
  assert.deepEqual(layoutOcrPages(pages), [1, 2]);
});

test('the pages the read tier says OCR read come back once each, in page order, and no other reader counts', () => {
  const tier = {
    pages: [
      { page: 3, reader: 'ocr' },
      { page: 1, reader: 'model' },
      { page: 2, reader: 'ocr' },
      { page: 4, reader: 'text' },
      { page: 3, reader: 'ocr' },
    ],
  };
  assert.deepEqual(ocrPages(tier), [2, 3]);
});

test('a read with no tier, or no page data in it, names no page', () => {
  assert.deepEqual(ocrPages(undefined), []);
  assert.deepEqual(ocrPages(null), []);
  assert.deepEqual(ocrPages({}), []);
  assert.deepEqual(ocrPages({ pages: null }), []);
});
