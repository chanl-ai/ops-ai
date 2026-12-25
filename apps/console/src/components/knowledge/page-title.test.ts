import assert from 'node:assert/strict';
import { test } from 'node:test';

import { titleClash } from './page-title.ts';

const rows = [
  { title: 'Wire fees', docType: 'typed' },
  { title: 'Card limits', docType: 'pdf' },
  { title: 'Wire fees 2026', docType: 'typed' },
];

test('a page with the same title, whatever its case and outer spaces, is the page a save would replace', () => {
  assert.equal(titleClash(rows, '  wire FEES '), 'page');
});

test('a title that only starts like another is free', () => {
  assert.equal(titleClash(rows, 'Wire'), null);
  assert.equal(titleClash(rows, 'Wire fees 2027'), null);
});

test('a document that is not a page is not replaced by a page: the clash says so', () => {
  assert.equal(titleClash(rows, 'Card limits'), 'document');
});

test('a page wins over a document of the same title, since the page is what gets replaced', () => {
  assert.equal(titleClash([{ title: 'Fees', docType: 'pdf' }, { title: 'Fees', docType: 'typed' }], 'Fees'), 'page');
});
