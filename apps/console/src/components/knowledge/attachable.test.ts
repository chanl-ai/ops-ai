import assert from 'node:assert/strict';
import { test } from 'node:test';

import { attachable } from './attachable.ts';

const row = (id: string, kbs: string[] = []) => ({ id, usedByKbIds: kbs });

test('sources the base already reads are left out, and the count is of the rest', () => {
  const page = [row('a', ['kb1']), row('b'), row('c', ['kb2']), row('d', ['kb1', 'kb2'])];
  const got = attachable(page, 'kb1', { total: 25, attached: 2, searching: false });
  assert.deepEqual(got.rows.map((r) => r.id), ['b', 'c']);
  assert.equal(got.line, 'Showing 2 of 23 sources. Search to find the others.');
});

test('every other source on one page: the count alone', () => {
  assert.equal(attachable([row('a', ['kb1']), row('b'), row('c')], 'kb1', { total: 3, attached: 1, searching: false }).line, '2 sources');
  assert.equal(attachable([row('b')], 'kb1', { total: 1, attached: 0, searching: false }).line, '1 source');
});

test('a search counts what it found that can be attached, and says when the page holds only attached ones', () => {
  assert.equal(attachable([row('a', ['kb1']), row('b')], 'kb1', { total: 2, attached: 5, searching: true }).line, '1 source found');
  assert.equal(attachable([row('a', ['kb1'])], 'kb1', { total: 1, attached: 5, searching: true }).line, 'Every source found already feeds this knowledge base.');
  assert.equal(attachable([row('b'), row('c')], 'kb1', { total: 40, attached: 5, searching: true }).line, 'Showing 2 of up to 40 found. Type more of the name to narrow it.');
});

test('no other source at all', () => {
  assert.equal(attachable([row('a', ['kb1'])], 'kb1', { total: 1, attached: 1, searching: false }).line, 'Every source of the team already feeds this knowledge base.');
});
