import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { SourceInputField } from '../../lib/types/knowledge.ts';
import { changedValues, initialValues, valueErrors } from './source-values.ts';

// The website kind's inputs as its plugin declares them: a list is required unless it says otherwise.
const website: Record<string, SourceInputField> = {
  start: { type: 'array', description: 'Start pages or sitemap addresses, one site' },
  include: { type: 'array', required: false },
  exclude: { type: 'array', required: false },
};

test('a required list starts with one empty field to type in, an optional list starts empty, and an empty start is still refused by name', () => {
  const values = initialValues(website);
  assert.deepEqual(values, { start: [''], include: [], exclude: [] });
  const errors = valueErrors(website, values);
  assert.deepEqual(Object.keys(errors), ['start']);
  assert.match(errors.start ?? '', /start address/i);
  // What was saved is kept as it is, and a typed address clears the refusal.
  assert.deepEqual(initialValues(website, { start: ['https://help.example.com'] }).start, ['https://help.example.com']);
  assert.deepEqual(valueErrors(website, { ...values, start: ['https://help.example.com'] }), {});
});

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
