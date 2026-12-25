import assert from 'node:assert/strict';
import { test } from 'node:test';

import { addedSummary, folderNames } from './added-files.ts';

test('a replaced file is named and not counted as added, and a folder file is sent under its path', () => {
  assert.deepEqual(addedSummary([{ name: 'east/fees.pdf', replaced: true }, { name: 'rates.pdf' }], 'Fees'), {
    title: 'Added 1 file to Fees',
    replaced: 'east/fees.pdf replaced the document of the same name.',
  });
  assert.equal(addedSummary([{ name: 'fees.pdf', replaced: true }], 'Fees').title, 'Replaced 1 document in Fees');
  assert.deepEqual(folderNames([{ fileId: 'f1', path: 'east/fees.pdf' }, { fileId: 'f2' }, { path: 'west/fees.pdf' }]), { f1: 'east/fees.pdf' });
});
