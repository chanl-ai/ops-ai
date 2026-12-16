import assert from 'node:assert/strict';
import { test } from 'node:test';

import { splitFieldsOf, stepsOfSplitFields } from './split-steps.ts';

// kb-service's default steps for a file source, in its order (ops_ingest DOCUMENTS_SPLIT).
const DEFAULT = ['structure', 'context_headers', 'table_rows'];

test('a base on the default steps keeps its Split choice and shows Table rows on', () => {
  assert.deepEqual(splitFieldsOf(DEFAULT), { split: 'structure', contextHeaders: true, tableRows: true, parentChild: false, clean: false });
  assert.equal(splitFieldsOf(['fixed', 'table_rows']).split, 'fixed');
});

// A base saved with its steps in another order reads as differing from kb-service's default, and a new source of it is
// then not offered the document card (service.py _base_split and create_source).
test('a save keeps the split step, in the default order, and writes table_rows only while the switch is on', () => {
  const fields = splitFieldsOf(DEFAULT);
  assert.deepEqual(stepsOfSplitFields(fields), DEFAULT);
  assert.deepEqual(stepsOfSplitFields({ ...fields, tableRows: false }), ['structure', 'context_headers']);
  assert.deepEqual(stepsOfSplitFields({ ...fields, split: 'fixed', parentChild: true }), ['fixed', 'context_headers', 'table_rows']);
});
