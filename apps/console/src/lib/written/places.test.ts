import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import type { Piece } from '../types/written.ts';
import { isNote, settled, standing } from './places.ts';

type Shared = { cases: { name: string; piece: Piece; stands: string[] }[]; notes: { name: string; piece: Piece; note: boolean }[] };

// The package's own test reads the same file, so one rule holds in the Word file, the count and on the page.
const shared: Shared = JSON.parse(readFileSync(new URL('../../../../../packages/ops_document_model/place-cases.json', import.meta.url), 'utf8'));

test('the-page-judges-a-place-as-the-service-does', async (t) => {
  assert.ok(shared.cases.length >= 20 && shared.notes.length >= 6, 'the shared cases were read');

  for (const { name, piece, stands } of shared.cases) {
    await t.test(`place: ${name}`, () => {
      assert.deepEqual(standing(piece), stands);
    });
    // Opening a document passes every stored piece through the rule. It may drop what no longer stands and nothing else.
    await t.test(`stored: ${name}`, () => {
      const { toConfirm: _listed, ...rest } = piece as Piece & { toConfirm?: string[] };
      const kept = settled(piece);
      assert.deepEqual(kept, stands.length ? { ...rest, toConfirm: stands } : rest);
      assert.deepEqual(settled(kept), kept);
    });
  }

  for (const { name, piece, note } of shared.notes) {
    await t.test(`note: ${name}`, () => {
      assert.equal(isNote(piece), note);
      // The note holds no place, so the rule leaves it as it is stored.
      assert.deepEqual(settled(piece), piece);
    });
  }

  await t.test('an older document without any list is left as it is stored', () => {
    const older: Piece[] = [
      { kind: 'text', text: 'Payment is due [see annex 2] within 30 days.' },
      { kind: 'heading', level: 2, text: 'Terms' },
      { kind: 'pageBreak' },
    ];
    assert.deepEqual(older.map(settled), older);
    assert.deepEqual(older.map(standing), [[], [], []]);
  });
});
