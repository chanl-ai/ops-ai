import assert from 'node:assert/strict';
import { test } from 'node:test';

import { requiredFieldsBlock } from '../../lib/read-state.ts';
import type { DocumentRead, Review } from '../../lib/types/domain.ts';
import { proposalNodes, taskView } from './task-regions.ts';

const conflicts = JSON.stringify({
  conflicts: [{ field: 'case_no', values: [{ source: 'attachment', value: 'NS-2026-GN-01187' }, { source: 'email', value: 'NS-2026-GN-01188' }] }],
});

test('a workflow step whose proposal holds two disagreeing values shows both on the task', () => {
  const view = taskView({ id: 'r1', title: 'The email and its attachment disagree', proposal: conflicts, workflowName: 'Mail' } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(text.includes('NS-2026-GN-01187') && text.includes('NS-2026-GN-01188'), text);
});

test('a held action whose proposal is plain JSON fields draws no proposal cards', () => {
  const view = taskView({ id: 'r2', title: 'Hold', proposal: '{"account":"CHQ-2219","amount":2000}', question: 'Hold it?', options: [], consequence: 'x' } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(!text.includes('Account') && !text.includes('CHQ-2219'), text);
});

test('a typed task whose proposal is a plain step summary shows no proposal cards', () => {
  const proposal = JSON.stringify({ moduleId: 'mod_core_banking', approvalId: 'ap_1', deciderTeam: 'team_platform', expiresAt: '2026-11-12T09:00:00Z' });
  const task = { type: { id: 'tool_access', version: 1, name: 'Tool access request' }, regions: [{ region: 'header', data: { title: 'Tool access request' } }], actions: [], warnings: [] };
  const view = taskView({ id: 'r3', title: 'Tool access request', proposal, task } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(!text.includes('mod_core_banking') && !text.includes('team_platform') && !text.includes('2026-11-12'), text);
});

test("an agent step's plan review shows the plan's steps on the task", () => {
  const proposal = 'Reply to the dispute\n1. Read the case\n2. Draft the reply';
  const view = taskView({ id: 'r4', title: 'Approve the plan for Draft the reply', proposal, question: 'Approve?', options: [], consequence: 'x' } as unknown as Review);
  const text = JSON.stringify(view.decide);
  assert.ok(text.includes('Reply to the dispute') && text.includes('Read the case') && text.includes('Draft the reply'), text);
});

test('a proposal that is a sentence, or malformed JSON, adds nothing', () => {
  assert.deepEqual(proposalNodes('Place a 24-hour hold'), []);
  assert.deepEqual(proposalNodes('{not json'), []);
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
