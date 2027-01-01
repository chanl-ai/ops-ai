import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { taskCard } from '../../lib/ops-card-mappers.ts';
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
});

/** Every row a person reads before deciding, the reply's email line by line, on the task's page and on its card in chat. */
const rowsOf = (r: Review) => {
  const { body } = taskCard(r);
  const view = taskView(r);
  const reply = [...view.evidence, ...view.decide].flatMap((n) =>
    n.type === 'email' && n.label === 'The reply' ? [{ label: 'Mailbox', value: n.from }, { label: 'To', value: n.to }, { label: 'Subject', value: n.subject }, { label: 'Body', value: n.body }] : [],
  );
  const page = [...reply, ...view.decide.flatMap((n) => (n.type === 'entity' ? n.fields.filter((f) => !f.href) : n.type === 'confirm' ? (n.details ?? []) : []))];
  return [page, body.kind === 'facts' ? body.facts.filter((f) => !['Asked', 'Proposed'].includes(f.label)) : []].map((rows) => rows.map((f) => `${f.label}: ${f.value}`));
};

test('a held call shows each input once, on the page and on the chat card, as the server answers', () => {
  const replies = JSON.parse(readFileSync(new URL('../../../../../services/agents-service/tests/fixtures/reply-pins-held-call.json', import.meta.url), 'utf8')) as Record<string, Review>;
  const said = (fields: { label: string; value: string }[]) => fields.map((f) => `${f.label}: ${f.value}`).sort();
  for (const [step, review] of Object.entries(replies)) {
    const preview = review.task?.regions.find((x) => x.region === 'write_preview')?.data.fields as { label: string; value: string }[];
    const sent = review.actionFields ?? preview;
    const [page, card] = rowsOf(review);
    // The page shows what each choice sends; a card names choices that send different calls, and shows none of them.
    const several = (review.options ?? []).filter((o) => o.fields?.length).length > 1;
    assert.deepEqual([...page].sort(), said(review.options?.flatMap((o) => o.fields ?? []) ?? sent), step);
    assert.deepEqual([...card].sort(), several ? [`Choices: ${review.options!.map((o) => o.label).join(', ')}`] : said(sent), step);
    if (['two_choices', 'approve_second'].includes(step))
      for (const amount of ['Amount: 3,250.00 CAD', 'Amount: 500.00 EUR']) assert.ok(page.includes(amount), `${step} leaves out ${amount}`);
  }
});

test('a value that is not sent is on neither screen, and a reply whose body has markup keeps its row', () => {
  const region = { region: 'write_preview', data: { fields: [{ label: 'Amount', value: '9,999.00 CAD' }] } };
  const task = { type: { id: 'write_approval', version: 1, name: 'Write approval' }, regions: [region], actions: [], warnings: [] };
  const held = { id: 'r9', title: 'Hold', task, actionFields: [{ label: 'Amount', value: '3,250.00 CAD' }] } as unknown as Review;
  for (const rows of rowsOf(held)) assert.deepEqual(rows, ['Amount: 3,250.00 CAD']);
  const options = [{ name: 'approve', fields: held.actionFields }, { name: 'keep', fields: [] }];
  const kept = { ...held, status: 'approved', option: 'keep', options, actionFields: undefined, task: { ...task, regions: [] } } as unknown as Review;
  for (const rows of rowsOf(kept)) assert.ok(!rows.some((x) => x.startsWith('Amount')), rows.join());
  // Once a choice is taken, the page shows what that choice sent, under its name; a declined one that sent nothing
  // leaves what was proposed.
  const [lot, little, note] = [['Amount', '3,250.00 CAD'], ['Amount', '500.00 EUR'], ['Note', 'Refused']].map(([label, value]) => [{ label, value }]);
  const named = [{ name: 'hold_little', label: 'Hold a little', fields: little }, { name: 'hold_lot', label: 'Hold a lot', fields: lot }];
  const pair = [{ name: 'approve', label: 'Approve', fields: lot }, { name: 'reject', label: 'Reject', fields: note }];
  const typed = { ...task, regions: [] };
  const taken: [object, string[], string[]][] = [
    [{ options: named, status: 'approved', option: 'hold_lot', actionFields: lot }, ['Amount: 3,250.00 CAD'], ['Hold a lot']],
    [{ task: typed, options: pair, status: 'approved', option: 'approve', actionFields: lot }, ['Amount: 3,250.00 CAD'], ['Approve']],
    [{ task: typed, options: pair, status: 'rejected', option: 'reject', actionFields: note }, ['Note: Refused'], ['Reject']],
  ];
  for (const [r, sent, titles] of taken) {
    const review = { id: 'r11', title: 'Hold', ...r } as unknown as Review;
    for (const rows of rowsOf(review)) assert.deepEqual(rows, sent);
    assert.deepEqual(taskView(review).decide.map((n) => n.type === 'confirm' && n.title), titles);
  }
  // Approve's call takes no inputs, so the only rows are Reject's: they stand under Reject.
  const bare = [{ name: 'approve', label: 'Approve', consequence: 'Releases the hold', fields: [] }, { name: 'reject', label: 'Reject', fields: note }];
  const waits = taskView({ id: 'r13', title: 'Hold', task: typed, options: bare, status: 'pending' } as unknown as Review).decide;
  assert.deepEqual(waits.map((n) => n.type === 'confirm' && [n.title, n.details?.length]), [['Approve', 0], ['Reject', 1]]);
  const alone = taskView({ id: 'r14', title: 'Hold', task: typed, options: [{ name: 'approve', fields: [] }, bare[1]], status: 'pending' } as unknown as Review).decide;
  assert.deepEqual(alone.map((n) => n.type === 'confirm' && n.title), ['What it changes · Reject']);
  const declined = { id: 'r12', title: 'Hold', options: [...named, { name: 'reject', label: 'Reject', fields: [] }], status: 'rejected', option: 'reject', actionFields: little };
  assert.deepEqual(rowsOf(declined as unknown as Review), [['Amount: 500.00 EUR', 'Amount: 3,250.00 CAD'], ['Choices: Hold a little, Hold a lot, Reject']]);
  const body = '<p>Paid</p><p hidden>twice</p>';
  const reply = { to: 'a@x.example', mailbox: null, subject: 'Paid', body, cases: [] };
  const view = taskView({ id: 'r10', title: 'Send', task: { ...task, regions: [] }, reply, actionFields: [{ label: 'Body', value: body }] } as unknown as Review);
  assert.ok(view.decide.some((n) => n.type === 'confirm' && n.details?.some((f) => f.value === body)), JSON.stringify(view.decide));
});

test('a row is left out only for the very same text, and two inputs of one call are never one row', () => {
  const task = {
    type: { id: 'generic_decision', version: 1, name: 'Decision' },
    regions: [{ region: 'facts', data: { facts: [{ label: 'Version', value: '1.1' }, { label: 'Account', value: 'CHQ-2219' }] } }],
    actions: [],
    warnings: [],
  };
  const actionFields = [{ label: 'Version', value: '1.10' }, { label: 'Account', value: 'CHQ-2219' }, { label: 'Account', value: 'CHQ-2219' }];
  const [page, card] = rowsOf({ id: 'r8', title: 'Release', task, actionFields } as unknown as Review);
  assert.deepEqual(page, ['Version: 1.1', 'Account: CHQ-2219', 'Version: 1.10', 'Account: CHQ-2219']);
  assert.deepEqual(card, ['Version: 1.10', 'Account: CHQ-2219', 'Account: CHQ-2219']);
});
