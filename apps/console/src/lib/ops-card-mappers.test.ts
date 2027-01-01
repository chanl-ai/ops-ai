import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { CaseRecordDetail } from '@/lib/types/case-records';
import type { Review } from '@/lib/types/domain';
import type { EngineRunDetail } from '@/lib/types/engine';

import { caseCard, missingCard, runCard, taskCard, taskDecision } from './ops-card-mappers.ts';

const review = (over: Partial<Review>): Review =>
  ({ id: 'rv_1', title: 'Give Priya Nair a provisional credit?', status: 'pending', canDecide: true, kind: 'action', customer: 'Priya Nair', workflowName: 'Card dispute', amount: 412.5, currency: 'CAD', createdAt: '2026-10-22T10:00:00Z', policy: { reviewers: 'Dispute reviewers' }, ...over }) as unknown as Review;

test('a Human Task offers its decision only while open, to a person who may decide it, as a plain approve or reject', () => {
  assert.equal(taskDecision(review({})), 'buttons');
  assert.equal(taskDecision(review({ canDecide: false })), 'open-only');
  assert.equal(taskDecision(review({ options: [{ name: 'hold' }] as unknown as Review['options'] })), 'open-only');
  assert.equal(taskDecision(review({ status: 'approved', decidedBy: 'Maya Okafor' })), 'decided');
});

test('an open task names the team that decides it, a decided one who decided it, and an amount that needs a step-up is the fact the decision turns on', () => {
  assert.equal(taskCard(review({ canDecide: false, decidingTeam: { id: 'team_1', name: 'Card Disputes' } })).status?.text, 'Waiting for Card Disputes');
  assert.equal(taskCard(review({ status: 'approved', decidedBy: 'Maya Okafor' })).status?.text, 'Approved by Maya Okafor');
  const money = taskCard(review({ stepUp: true }));
  const amount = money.body.kind === 'facts' ? money.body.facts.find((f) => f.label === 'Amount') : undefined;
  assert.equal(amount?.warn, true);
  assert.match(amount?.value ?? '', /412\.50/);
});

test('a task two people approve counts its approvals, and the first of them is asked nothing more', () => {
  const two = { status: 'in_review', approvalsNeeded: 2, approvals: ['maya@harborpine.example'] } as Partial<Review>;
  const seen = (over: Partial<Review>) => {
    const r = review({ ...two, ...over });
    const card = taskCard(r);
    const count = card.body.kind === 'facts' ? card.body.facts.find((f) => f.label === 'Approvals')?.value : undefined;
    return [card.status?.text, count, taskDecision(r)];
  };
  assert.deepEqual(seen({ viewerApproved: true }), ['Waiting for a second approver', '1 of 2', 'open-only']);
  assert.deepEqual(seen({ viewerApproved: false }), ['Waiting for you', '1 of 2', 'buttons']);
  assert.deepEqual(seen({ viewerApproved: false, canDecide: false }), ['Waiting for Dispute reviewers', '1 of 2', 'open-only']);
  assert.deepEqual(seen({ status: 'approved', decidedBy: 'Ravi Menon' }), ['Approved by Ravi Menon', undefined, 'decided']);
});

test('cards never show raw JSON or engine keys', () => {
  const c = caseCard({ id: 'case_1', subject: 'Charged twice', status: 'waiting_on_customer', priority: 'high', customerName: 'Marcus Bell', assignee: null, resolutionDueAt: '2026-10-25T10:00:00Z', resolutionLeftS: 3600 } as unknown as CaseRecordDetail);
  const r = runCard({ id: 'wfrun_1', workflowId: 'card_dispute_intake', status: 'waiting', story: { lines: [{ text: 'Read the dispute email.' }] } } as unknown as EngineRunDetail);
  const shown = [c.status?.text, r.status?.text, r.title, ...(c.body.kind === 'facts' ? c.body.facts.map((f) => f.value) : []), ...(r.body.kind === 'steps' ? r.body.steps.map((s) => s.title) : [])];
  for (const text of shown) {
    assert.ok(text && !/[{}]|\b[a-z]+_[a-z_]+\b/.test(text), `shown as typed by the engine: ${text}`);
  }
  assert.deepEqual([c.status?.text, r.title], ['Waiting on the customer', 'Card dispute intake']);
});

test('a reference the reader cannot see says so and offers nothing', () => {
  const m = missingCard({ type: 'case', id: 'case_gone', missing: true });
  assert.match(m.title, /isn’t available to you/);
  assert.equal(m.body.kind, 'none');
});

test('a step that proposes data, not a sentence, does not show it as the proposal', () => {
  const card = taskCard(review({ proposal: '{"dispute": {"cardholder": "Marcus Bell"}}' }));
  assert.ok(card.body.kind === 'facts' && !card.body.facts.some((f) => f.label === 'Proposed'), JSON.stringify(card.body));
});

test('the chat card offers Approve only when it shows every value the call sends', () => {
  const actionFields = [{ label: 'Amount', value: '20,000.00 CAD' }, { label: 'Note', value: '(empty)' }, { label: '', value: 'ACC-1' }];
  const card = taskCard(review({ actionFields, proposal: 'Hold 20,000.00 on account ACC-1' }));
  const shown = card.body.kind === 'facts' ? card.body.facts.map((f) => `${f.label}: ${f.value}`) : [];
  assert.deepEqual(shown.filter((s) => /^(Amount|Note|\(no name\)):/.test(s)), ['Amount: 20,000.00 CAD', 'Note: (empty)', '(no name): ACC-1']);
  assert.ok(!shown.some((s) => s.startsWith('Proposed')), 'the rows show the whole call, so no sentence says it again');
  const read = { editable: false, records: [], schema: [] } as unknown as Review['read'];
  const checked = taskCard(review({ actionFields, read, proposal: 'Read 1 record from notice.pdf; 2 fields to check' }));
  assert.ok(checked.body.kind === 'facts' && checked.body.facts.some((f) => f.value.endsWith('2 fields to check')), JSON.stringify(checked.body));
  const many = Array.from({ length: 13 }, (_, i) => ({ label: `Line ${i + 1}`, value: 'x' }));
  assert.equal(taskDecision(review({ actionFields: many })), 'open-only');
});
