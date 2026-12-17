import assert from 'node:assert/strict';
import { test } from 'node:test';

import { layoutOcrPages } from './ocr-pages.ts';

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
