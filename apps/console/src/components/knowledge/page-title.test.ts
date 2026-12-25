import assert from 'node:assert/strict';
import { test } from 'node:test';

import { pageName, pageToReplace, titleClash } from './page-title.ts';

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

test('a page is stored under a name made from its title, so a title that differs only in marks is the same page', () => {
  assert.equal(titleClash([{ title: 'Fees', path: 'fees.md', docType: 'typed' }], 'Fees!'), 'page');
  assert.equal(titleClash([{ title: 'Wire fees', path: 'wire_fees.md', docType: 'typed' }], 'Wire: Fees'), 'page');
});

test('the name a page is written under is the one the service gives a page of that title', () => {
  assert.equal(pageName('Cash drawer limits'), 'cash_drawer_limits.md');
  assert.equal(pageName(' Fees! '), 'fees.md');
  assert.equal(pageName('!!!'), 'page.md');
});

test('a page saved under another name with the same title is replaced under its own name, never beside it', () => {
  const old = { title: 'Cash drawer limits', path: 'cash-drawer-limits.md', docType: 'typed' };
  assert.equal(pageToReplace([old], 'Cash drawer limits')?.path, 'cash-drawer-limits.md');
  assert.equal(pageToReplace([old, { title: 'Cash drawer limits', path: 'cash_drawer_limits.md', docType: 'typed' }], 'cash drawer limits')?.path, 'cash_drawer_limits.md');
});

test('a file that happens to carry a page’s name is not a page and is not replaced', () => {
  assert.equal(titleClash([{ title: 'Fee list', path: 'fees.md', docType: 'md' }], 'Fees'), null);
  assert.equal(pageToReplace([{ title: 'Fees', path: 'fees.md', docType: 'md' }], 'Fees'), null);
});
