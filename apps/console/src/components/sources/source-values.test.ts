// Unit test because: a walk does not see which values a source sends.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { changedValues } from './source-values.ts';

const saved = { start: ['https://help.example.com/sitemap.xml'], include: ['/claims/**', '/fees/**'], max_pages: 500 };

test('a source sends only the values that changed, without blank rows; a list with every row cleared is sent empty', () => {
  assert.deepEqual(changedValues({ ...saved, max_pages: 50, include: ['/claims/**', ' /rates/** ', ''] }, saved), { max_pages: 50, include: ['/claims/**', '/rates/**'] });
  assert.deepEqual(changedValues({ ...saved, include: ['', ''] }, saved), { include: [] });
  assert.equal(changedValues({ ...saved, include: [...saved.include, ''] }, saved), undefined);
});
