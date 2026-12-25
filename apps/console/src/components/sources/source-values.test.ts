import assert from 'node:assert/strict';
import { test } from 'node:test';

import { changedValues } from './source-values.ts';

const saved = { start: ['https://help.example.com/sitemap.xml'], include: ['/claims/**', '/fees/**'], max_pages: 500 };

test('a cleared pattern row is dropped, so the saved list is the rows that say something', () => {
  assert.deepEqual(changedValues({ ...saved, include: ['/claims/**', '  '] }, saved), { include: ['/claims/**'] });
});

test('a blank row added and nothing else is no change at all', () => {
  assert.equal(changedValues({ ...saved, include: ['/claims/**', '/fees/**', ''] }, saved), undefined);
});

test('only what changed is sent, a new limit among it; patterns are trimmed', () => {
  assert.deepEqual(changedValues({ ...saved, max_pages: 50, include: ['/claims/**', '/fees/**', ' /rates/** '] }, saved), { max_pages: 50, include: ['/claims/**', '/fees/**', '/rates/**'] });
});

test('every row cleared saves an empty list, not a list of blanks', () => {
  assert.deepEqual(changedValues({ ...saved, include: ['', ''] }, saved), { include: [] });
});
