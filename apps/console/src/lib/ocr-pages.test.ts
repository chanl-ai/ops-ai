import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ocrPages } from './ocr-pages.ts';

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
