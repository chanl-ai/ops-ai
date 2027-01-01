import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { dateOnly } from '../../lib/format.ts';
import { taskCard } from '../../lib/ops-card-mappers.ts';
import { requiredFieldsBlock } from '../../lib/read-state.ts';
import type { DocumentRead, Review } from '../../lib/types/domain.ts';
import type { KindNode } from '../../lib/types/widgets.ts';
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
});

const lines = (rows: { label: string; value: unknown }[]) => rows.map((f) => `${f.label}: ${f.value}`);
const mailRows = (n: Extract<KindNode, { type: 'email' }>) => [{ label: 'Mailbox', value: n.from }, { label: 'To', value: n.to }, { label: 'Subject', value: n.subject }, { label: 'Body', value: n.body }];

/** Every row a person reads before deciding, the reply's email line by line, on the task's page and on its card in chat. */
const rowsOf = (r: Review) => {
  const { body } = taskCard(r);
  const view = taskView(r);
  const reply = [...view.evidence, ...view.decide].flatMap((n) => (n.type === 'email' && n.label === 'The reply' ? mailRows(n) : []));
  const page = [...reply, ...view.decide.flatMap((n) => (n.type === 'entity' ? n.fields.filter((f) => !f.href) : n.type === 'confirm' ? (n.details ?? []) : []))];
  return [page, body.kind === 'facts' ? body.facts.filter((f) => !['Asked', 'Proposed'].includes(f.label)) : []].map(lines);
};

/** The block that lists the cases a reply is for: the step's own, whichever choice is taken. */
const CASES = 'Cases this covers';

/** What a task's page shows under each choice, and under '' what stands without a choice's name. */
const byChoice = (r: Review) => {
  const view = taskView(r);
  const labels = (r.options ?? []).map((o) => o.label ?? o.name);
  const boxes = view.decide.flatMap((n) => (n.type === 'confirm' ? [n] : []));
  const nameOf = (title: string) => labels.find((l) => title === l || title === `What it changes · ${l}`) ?? '';
  const under: Record<string, string[]> = {};
  const add = (name: string, rows: { label: string; value: unknown }[]) => rows.length && (under[name] = [...(under[name] ?? []), ...lines(rows)]);
  for (const b of boxes) add(nameOf(b.title), b.details ?? []);
  for (const n of [...view.evidence, ...view.decide]) {
    if (n.type === 'email' && n.label === 'The reply') add('', mailRows(n));
    if (n.type === 'entity' && n.title !== CASES) add('', n.fields.filter((f) => !f.href));
  }
  const rest = { ...view, actions: undefined, decide: view.decide.filter((n) => n.type !== 'confirm' || !nameOf(n.title)) };
  return { under, titles: boxes.map((b) => nameOf(b.title)), question: view.question, rest: JSON.stringify({ ...rest, technical: undefined }), log: JSON.stringify(rest.technical) };
};

type Cell = { sends: Record<string, { label: string; value: string }[]>; shows: string[]; review: Review };

for (const kind of ['action', 'reply', 'read'])
  test(`under each choice stands what that choice sends, on the page and on the chat card: ${kind}`, () => {
    const cells = JSON.parse(readFileSync(new URL(`../../../../../services/agents-service/tests/fixtures/choice-table-${kind}.json`, import.meta.url), 'utf8')) as Record<string, Cell>;
    const wrong: string[] = [];
    for (const [cell, { sends, shows, review }] of Object.entries(cells)) {
      const check = (what: string, seen: unknown, due: unknown) => {
        if (JSON.stringify(seen) !== JSON.stringify(due)) wrong.push(`${cell}: ${what} ${JSON.stringify(seen)}, not ${JSON.stringify(due)}`);
      };
      // The recording leaves out the buttons: the service's table checks their words.
      if (review.task) review.task.actions = [];
      const { under, titles, question, rest, log } = byChoice(review);
      const ownCall = Object.keys(sends).every((name) => name === '' || name === 'Approve');
      const due = Object.fromEntries(shows.map((name) => [name, lines(sends[name]).sort()]));
      const sorted = Object.fromEntries(shows.concat(Object.keys(under)).map((name) => [name, [...(under[name] ?? [])].sort()]));
      // Approve's call, when it is the only one, needs no name; any other stands under its choice and nowhere else.
      if (ownCall) check('the page shows', Object.values(under).flat().sort(), Object.values(due).flat());
      else check('the page shows', sorted, due);
      const taken = !ownCall && shows.length === 1 && shows[0].toLowerCase() === review.option;
      if (taken) check('the choice taken is named', titles, shows);
      const extra = taskView(review).decide.flatMap((n) => (n.type === 'confirm' && n.title.startsWith('What it changes') ? [n.title] : []));
      if (ownCall && shows[0] === 'Approve') check('the rows added are named', extra.filter((title) => title !== 'What it changes · Approve'), []);
      const quiet = Object.entries(sends).filter(([name]) => !ownCall || !shows.includes(name)).flatMap(([, rows]) => rows.map((f) => JSON.stringify(f.value).slice(1, -1)));
      check('without a name stand', quiet.filter((value) => rest.includes(value)), []);
      // The run's own log, folded away, holds the call that went out and no other.
      check('the log holds', quiet.filter((value) => log?.includes(value) && !(taken && due[shows[0]].some((x) => JSON.stringify(x).slice(1, -1).endsWith(`: ${value}`)))), []);
      const covered = taskView(review).decide.flatMap((n) => (n.type === 'entity' && n.title === CASES ? n.fields : []));
      if (review.reply?.cases?.length) check('the cases listed are', covered.length, 1);
      if (!ownCall) check('the question names', quiet.filter((value) => question.includes(value)), []);
      const { body } = taskCard(review);
      const facts = body.kind === 'facts' ? lines(body.facts.filter((f) => !['Asked', 'Decided'].includes(f.label) && !(f.label === 'Proposed' && review.read))) : [];
      const named = taken ? [`Chosen: ${shows[0]}`] : [`Choices: ${(review.options ?? []).map((o) => o.label).join(', ')}`];
      check('the card shows', facts.sort(), (ownCall ? Object.values(due).flat() : taken ? [...due[shows[0]], ...named] : shows.length ? named : []).sort());
    }
    assert.deepEqual(wrong, [], `${wrong.length} of ${Object.keys(cells).length} cells\n${wrong.join('\n')}`);
  });

test('a value that is not sent is on neither screen, and a reply whose body has markup keeps its row', () => {
  const region = { region: 'write_preview', data: { fields: [{ label: 'Amount', value: '9,999.00 CAD' }] } };
  const task = { type: { id: 'write_approval', version: 1, name: 'Write approval' }, regions: [region], actions: [], warnings: [] };
  const held = { id: 'r9', title: 'Hold', task, actionFields: [{ label: 'Amount', value: '3,250.00 CAD' }] } as unknown as Review;
  for (const rows of rowsOf(held)) assert.deepEqual(rows, ['Amount: 3,250.00 CAD']);
  const options = [{ name: 'approve', fields: held.actionFields }, { name: 'keep', fields: [] }];
  const kept = { ...held, status: 'approved', option: 'keep', options, actionFields: undefined, task: { ...task, regions: [] } } as unknown as Review;
  for (const rows of rowsOf(kept)) assert.ok(!rows.some((x) => x.startsWith('Amount')), rows.join());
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
