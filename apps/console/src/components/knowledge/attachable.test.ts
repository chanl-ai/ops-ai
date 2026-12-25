import assert from 'node:assert/strict';
import { test } from 'node:test';

import { attachLine, attachRows } from './attachable.ts';

const row = (id: string, kbs: string[] = []) => ({ id, usedByKbIds: kbs });

test('every source of the page is shown, in the order the service gave, with those the base reads marked', () => {
  const got = attachRows([row('a', ['kb1']), row('b'), row('c', ['kb2']), row('d', ['kb1', 'kb2'])], 'kb1');
  assert.deepEqual(got.map((r) => [r.id, r.attached]), [['a', true], ['b', false], ['c', false], ['d', true]]);
});

test('the line gives the service’s total and never a number worked out from the rows', () => {
  assert.equal(attachLine({ total: 25, pageSize: 50, searching: false }), '25 sources');
  assert.equal(attachLine({ total: 1, pageSize: 50, searching: false }), '1 source');
  assert.equal(attachLine({ total: 2, pageSize: 50, searching: true }), '2 sources found');
});

test('a team with more sources than one page is told how many there are and to search for the others', () => {
  assert.equal(attachLine({ total: 120, pageSize: 50, searching: false }), 'The first 50 of 120 sources. Search to find the others.');
  assert.equal(attachLine({ total: 120, pageSize: 50, searching: true }), 'The first 50 of 120 found. Type more of the name to narrow it.');
});
