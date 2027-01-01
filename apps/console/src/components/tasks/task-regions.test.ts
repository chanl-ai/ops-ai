import assert from 'node:assert/strict';
import { test } from 'node:test';

import { dateOnly } from '../../lib/format.ts';
import { requiredFieldsBlock } from '../../lib/read-state.ts';
import type { DocumentRead, Review } from '../../lib/types/domain.ts';
import { taskView } from './task-regions.ts';

const conflicts = JSON.stringify({
  conflicts: [{ field: 'case_no', values: [{ source: 'attachment', value: 'NS-2026-GN-01187' }, { source: 'email', value: 'NS-2026-GN-01188' }] }],
});

test('a workflow step whose proposal holds two disagreeing values shows both on the task', () => {
  const view = taskView({ id: 'r1', title: 'The email and its attachment disagree', proposal: conflicts, workflowName: 'Mail' } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(text.includes('NS-2026-GN-01187') && text.includes('NS-2026-GN-01188'), text);
});

const workflow = { kind: 'workflow' };
const decision = (regions: unknown[] = []) => ({ type: { id: 'generic_decision', version: 1, name: 'Decision' }, regions: [{ region: 'header', data: { title: 'Pay it?' } }, ...regions], actions: [], warnings: [] });
const rowsOn = (review: object) => taskView({ id: 'r2', title: 'Pay it?', origin: workflow, ...review } as unknown as Review).decide.flatMap((n) => (n.type === 'entity' ? n.fields.map((f) => [f.label, f.value]) : []));

test("a review step's summary is on the task as label and value, a missing amount named and a record's address left out", () => {
  const proposal = JSON.stringify({ claimant: 'Ruth Calloway', storm_date: '2026-12-18', payout: 8100, excess: null, member: { memberId: 40218 }, caseId: 'case_1793aa6f8294', files: ['fil_fb59325d0fcf44c59455e61de304067a'] });
  assert.deepEqual(rowsOn({ proposal, task: decision() }), [['Claimant', 'Ruth Calloway'], ['Storm date', dateOnly('2026-12-18')], ['Payout', '8,100'], ['Excess', '(empty)'], ['Member · Member id', '40218']]);
  // A reader without the right gets a masked number, which is not JSON any more.
  assert.deepEqual(rowsOn({ proposal: '{"payout": 8100, "member": {"memberId": [account]}}', task: decision() }), [['Payout', '8,100'], ['Member · Member id', 'Hidden']]);
});

test('a value the typed task already shows does not stand there twice', () => {
  const task = decision([{ region: 'facts', data: { facts: [{ label: 'Payout', value: '8,100.00' }, { label: 'Storm date', value: '2026-12-18' }] } }]);
  assert.deepEqual(rowsOn({ proposal: JSON.stringify({ payout: 8100, storm_date: '2026-12-18', claimant: 'Ruth Calloway' }), task }), [['Claimant', 'Ruth Calloway'], ['Payout', '8,100.00'], ['Storm date', '2026-12-18']]);
});

test("an agent step's plan review shows the plan's steps on the task", () => {
  const proposal = 'Reply to the dispute\n1. Read the case\n2. Draft the reply';
  const view = taskView({ id: 'r4', title: 'Approve the plan for Draft the reply', proposal, question: 'Approve?', options: [], consequence: 'x' } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(text.includes('Reply to the dispute') && text.includes('Read the case') && text.includes('Draft the reply'), text);
});

test("a summary in words is on the task, a waiting call's own sentence is not repeated, and raw JSON never shows", () => {
  assert.deepEqual(rowsOn({ proposal: 'Place a 24-hour hold', task: decision() }), [['To read', 'Place a 24-hour hold']]);
  assert.deepEqual(rowsOn({ proposal: 'Place a 24-hour hold', consequence: 'The hold is placed.', task: decision() }), []);
  assert.deepEqual(rowsOn({ proposal: '{"not json', task: decision() }), [['To read', 'This summary cannot be shown.']]);
});

test("a typed read task keeps the review's own read, so its reason and the required fields it waits for reach the page", () => {
  // The form region's copy of the fields has no reason: only the review's own read says no model reply answered.
  const fields = [
    { key: 'debtor', label: 'Debtor', type: 'text', required: true, value: null },
    { key: 'caseNumber', label: 'Case number', type: 'text', required: true, value: null },
  ];
  const read: DocumentRead = {
    fileId: 'file_notice',
    fileName: 'restraining-notice.pdf',
    floor: null,
    editable: true,
    corrected: null,
    reason: { code: 'incomplete_reply', message: 'The model did not finish reading it.', cause: 'reply_cut_off', tries: 2 },
    schema: fields.map(({ key, label, type, required }) => ({ key, label, type, required })),
    records: [{ values: { debtor: null, caseNumber: null }, fields: {} }],
  };
  const task = { type: { id: 'document_read', version: 1, name: 'Check a document read' }, regions: [{ region: 'header', data: { title: 'Check restraining-notice.pdf' } }, { region: 'form', data: { fields } }], actions: [], warnings: [] };
  const view = taskView({ id: 'r5', title: 'Check restraining-notice.pdf', task, read } as unknown as Review);
  assert.equal(view.read?.reason?.code, 'incomplete_reply');
  assert.equal(requiredFieldsBlock(view.read, {}), 'Fill 2 required fields first: Debtor, Case number.');
  assert.equal(requiredFieldsBlock(view.read, { 0: { debtor: 'Priya Natarajan', caseNumber: 'RN-2041' } }), undefined);
});

test('a field a person corrected is no longer marked to check on the page, and does not count in the question', () => {
  const box = { page: 1, x: 0.1, y: 0.1, w: 0.2, h: 0.05 };
  const field = (corrected: boolean) => ({ value: 'Priya', extractedValue: 'Priya N', confidence: 0.5, needsReview: true, corrected, citation: null, boxes: [box] });
  const read: DocumentRead = {
    fileId: 'file_notice',
    fileName: 'notice.pdf',
    floor: 0.8,
    editable: true,
    corrected: null,
    schema: [{ key: 'debtor', label: 'Debtor', type: 'text', required: true }, { key: 'court', label: 'Court', type: 'text', required: false }],
    records: [{ values: { debtor: 'Priya', court: 'Priya' }, fields: { debtor: field(true), court: field(false) } }],
  };
  const task = { type: { id: 'document_read', version: 1, name: 'Check a document read' }, regions: [], actions: [], warnings: [] };
  const view = taskView({ id: 'r6', title: 'Check notice.pdf', task, read } as unknown as Review);
  const viewer = view.evidence.find((n) => n.type === 'viewer');
  assert.deepEqual(viewer?.type === 'viewer' && viewer.boxes?.map((b) => [b.key, b.check]), [['debtor', false], ['court', true]]);
  assert.equal(view.question, 'Check 1 field read from notice.pdf');
});

test('a waiting call shows every value it sends, whatever the facts and the question already say', () => {
  const task = {
    type: { id: 'generic_decision', version: 1, name: 'Decision' },
    regions: [
      { region: 'header', data: { title: 'Hold 500 on account ACC-1?' } },
      { region: 'facts', data: { facts: [{ label: 'Amount', value: '2,000' }, { label: 'Reason', value: 'hold' }] } },
    ],
    actions: [],
    warnings: [],
  };
  const actionFields = [{ label: 'Amount', value: '20,000' }, { label: 'Account', value: 'ACC-1' }];
  const text = JSON.stringify(taskView({ id: 'r7', title: 'Hold', task, actionFields } as unknown as Review).decide);
  for (const value of ['"2,000"', '"20,000"', '"hold"', '"ACC-1"']) assert.ok(text.includes(value), `${value} is not on the task: ${text}`);
  // Rows that one choice alone sends say which choice it is.
  const options = [{ name: 'approve' }, { name: 'reject', label: 'Reject', fields: [{ label: 'Note', value: 'sent back' }] }];
  const chosen = taskView({ id: 'r8', title: 'Hold', task, options } as unknown as Review).decide;
  assert.ok(chosen.some((n) => n.type === 'confirm' && n.title === 'What it changes · Reject'), JSON.stringify(chosen));
});
