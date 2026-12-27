import assert from 'node:assert/strict';
import { test } from 'node:test';

import { asDocumentRead, readRows } from './read-rows.ts';
import type { Extraction } from './types/extractions.ts';

/**
 * A file's read reaches the read check the way a Human Task's does: documents-service holds what each reader read and
 * what the judge chose beside the result, keyed by path, and the file's Fields and Preview tabs must show it on the
 * field, the group's field and the list's cell it belongs to.
 */
const leaf = (value: unknown, status = 'found') => ({ value, extractedValue: value, confidence: 0.9, needsReview: status !== 'found', status, citation: { page: 1, quote: String(value) } });

const SCHEMA = [
  { key: 'name', label: 'Name', type: 'text', required: true },
  { key: 'bill_to', label: 'Bill to', type: 'group', required: false, fields: [{ key: 'state', label: 'State', type: 'text' }] },
  { key: 'lines', label: 'Lines', type: 'list', required: false, fields: [{ key: 'amount', label: 'Amount', type: 'money' }] },
];

const extraction = (over: Record<string, unknown>) =>
  ({
    id: 'ext_1',
    fileId: 'file_1',
    status: 'done',
    schema: SCHEMA,
    fields: {
      name: leaf('Priya', 'judged'),
      bill_to: { value: {}, needsReview: false, fields: { state: leaf('ON') } },
      lines: { value: [], needsReview: true, rows: [{ page: 1, quote: 'Item 0', cells: { amount: leaf(4.5, 'disagreed') } }] },
    },
    ...over,
  }) as unknown as Extraction;

const SIDES = { first: 'Priya N', second: 'Priya', judge: 'Priya', doubts: [] };

test('what each reader read and the judge chose reaches the field, a group field and a list cell by path', () => {
  const read = asDocumentRead(
    extraction({ reads: { name: SIDES, 'bill_to.state': { first: 'ON', second: 'QC', judge: 'ON', doubts: [] }, 'lines[0].amount': { first: 4.5, second: 5.5, judge: null, doubts: ['readers disagree'] } } }),
    'invoice.pdf',
  );
  const byPath = Object.fromEntries(readRows(read, 0).map((r) => [r.path, r.read?.reads]));
  assert.deepEqual(byPath['name'], SIDES);
  assert.deepEqual(byPath['bill_to.state'], { first: 'ON', second: 'QC', judge: 'ON', doubts: [] });
  assert.deepEqual(byPath['lines[0].amount'], { first: 4.5, second: 5.5, judge: null, doubts: ['readers disagree'] });
});

test('an entry the readers agreed on adds nothing, and a read of several records is left as served', () => {
  const agreed = asDocumentRead(extraction({ reads: { name: { first: 'Priya', second: 'Priya', judge: null, doubts: [] } } }), 'invoice.pdf');
  assert.equal(readRows(agreed, 0).find((r) => r.path === 'name')?.read?.reads, undefined);
  const many = asDocumentRead(
    extraction({ fields: null, records: [{ values: {}, fields: { name: leaf('Priya') } }], reads: { name: SIDES } }),
    'invoice.pdf',
  );
  assert.equal(readRows(many, 0).find((r) => r.path === 'name')?.read?.reads, undefined);
});
