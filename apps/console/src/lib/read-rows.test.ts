import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { DocumentRead } from './types/domain.ts';

/**
 * The rows the Fields tab lists for one record of a document read (Human Task, run step and Files panel alike), from
 * the read contract (agents-service read view). `lib/read-rows.ts` is where the ordering and marking logic lives so it
 * can be tested without rendering; today it sits inside components/reviews/document-read.tsx, which sorts doubtful
 * fields first (:124), lifts them into a To check table (:131-132) and lifts key fields into their own table (:237).
 * The module is loaded by a name held in a variable so this file type-checks before the module exists; the failure
 * below is then the missing module, and once it exists, the order assertions are what fail until the sorts are gone.
 */
type Row = { path: string; status: string | null; reason: string | null; check: boolean };
type ReadRows = {
  /** Every field, group, list, row and cell of the record, in the type's order with groups and lists where they sit. */
  readRows(read: DocumentRead, record: number): Row[];
  /** How many leaves and cells need a check: the count shown above the fields. */
  fieldsToCheck(read: DocumentRead, record: number): number;
};
const load = async (): Promise<ReadRows> => {
  const specifier = './read-rows.ts';
  return (await import(specifier)) as ReadRows;
};

const leaf = (value: unknown, status: string, extra: Record<string, unknown> = {}) => ({
  value,
  extractedValue: value,
  confidence: 0.9,
  needsReview: !['found', 'confirmed', 'corrected'].includes(status),
  status,
  citation: { page: 1, quote: String(value) },
  boxes: [],
  ...extra,
});

const cells = (i: number, amount: Record<string, unknown>) => ({ desc: { ...leaf(`Item ${i}`, 'found'), path: `lines[${i}].desc` }, amount });

// Document order: name, bill_to (name, state), lines (3 rows), total. `name` and the third row's amount are in doubt and
// `total` is a key field: none of them may move ahead of the fields before it.
const READ = {
  fileId: 'file_scan',
  fileName: 'invoice.pdf',
  floor: 0.8,
  schema: [
    { key: 'name', label: 'Name', type: 'text', required: true },
    { key: 'bill_to', label: 'Bill to', type: 'group', required: false, fields: [{ key: 'name', label: 'Name', type: 'text' }, { key: 'state', label: 'State', type: 'text' }] },
    { key: 'lines', label: 'Lines', type: 'list', required: false, fields: [{ key: 'desc', label: 'Description', type: 'text' }, { key: 'amount', label: 'Amount', type: 'money' }] },
    { key: 'total', label: 'Total', type: 'money', required: true, keyField: true },
  ],
  records: [
    {
      values: {},
      fields: {
        name: { ...leaf('Priya', 'rejected', { reason: 'check:format' }), path: 'name' },
        bill_to: { value: {}, needsReview: true, fields: { name: { ...leaf('Acme', 'found'), path: 'bill_to.name' }, state: { ...leaf('ON', 'disagreed', { reason: 'the readers disagree' }), path: 'bill_to.state' } } },
        lines: {
          value: [],
          needsReview: true,
          rows: [0, 1, 2].map((i) => ({ page: 1, quote: `Item ${i}`, cells: cells(i, { ...leaf(4.5, i === 2 ? 'disagreed' : 'found', i === 2 ? { reason: 'the readers disagree' } : {}), path: `lines[${i}].amount` }) })),
        },
        total: { ...leaf(13.5, 'found'), path: 'total' },
      },
    },
  ],
  editable: true,
  corrected: null,
} as unknown as DocumentRead;

test('a read lists its fields in the type’s order, marks the doubtful ones where they sit, and counts them', async () => {
  const { readRows, fieldsToCheck } = await load();
  const rows = readRows(READ, 0);
  const leaves = ['name', 'bill_to.name', 'bill_to.state', 'lines[0].desc', 'lines[0].amount', 'lines[1].desc', 'lines[1].amount', 'lines[2].desc', 'lines[2].amount', 'total'];
  assert.deepEqual(
    rows.filter((r) => leaves.includes(r.path)).map((r) => r.path),
    leaves,
    'no field moves ahead of the others for its status or for being a key field',
  );
  // The doubtful leaf and cells carry their own status, reason and check mark; the found ones carry none.
  const marked = rows.filter((r) => leaves.includes(r.path) && r.check).map((r) => [r.path, r.status, r.reason]);
  assert.deepEqual(marked, [
    ['name', 'rejected', 'check:format'],
    ['bill_to.state', 'disagreed', 'the readers disagree'],
    ['lines[2].amount', 'disagreed', 'the readers disagree'],
  ]);
  assert.equal(fieldsToCheck(READ, 0), 3);
});
