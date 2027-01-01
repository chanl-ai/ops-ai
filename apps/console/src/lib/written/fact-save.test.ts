import assert from 'node:assert/strict';
import { test } from 'node:test';
import { factNotSaved, undoFact } from './fact-save.ts';

const refused = (status: number, code?: string, details?: object) => Object.assign(new Error('ops[0]: server words'), { status, code, details });

test('a value written meanwhile is shown beside mine, and keeping mine is sent over that revision', () => {
  const stale = refused(409, 'stale_piece', { revision: 7, pieces: [{ id: 'field.client', kind: 'field', value: 'Birch' }] });
  assert.deepEqual(factNotSaved(stale, 'client'), { theirs: 'Birch', seen: 7 });
  // Removed meanwhile: no part is sent for it.
  assert.deepEqual(factNotSaved(refused(409, 'stale_piece', { revision: 8, pieces: [] }), 'client'), { theirs: '', seen: 8 });
});

test('Undo puts the earlier value back, an emptied one included, and writes over nothing changed meanwhile', async () => {
  const wrote: [string, number][] = [];
  const holding = (value: string) => ({ read: async () => ({ revision: 9, fields: { client: value } }), write: async (next: string, seen: number) => void wrote.push([next, seen]) });
  // The first value of a fact: its Undo writes none, which brings the mark back.
  assert.equal(await undoFact(holding('Birch'), { name: 'client', from: 'Birch', to: '' }), null);
  assert.deepEqual(await undoFact(holding('Cedar'), { name: 'client', from: 'Birch', to: 'Alder' }), { theirs: 'Cedar', seen: 9 });
  assert.deepEqual(wrote, [['', 9]]);
});
