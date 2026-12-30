import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { BEFORE_WORDS, CURRENCY_SIGNS, CURRENCY_WORDS, DOLLAR_COUNTRIES, SCALES, SHORT_FORMS, THOUSANDTHS } from './amounts.ts';
import { amountsBlock, citationSource, correctedRecords, readBadge, typed, waitReason } from './read-state.ts';
import type { DocumentRead } from './types/domain.ts';
import type { Extraction } from './types/extractions.ts';

const field = (confidence: number | null, extra: Record<string, unknown> = {}) => ({ value: 'x', extractedValue: 'x', confidence, needsReview: true, citation: null, ...extra });

const read = (over: Partial<Extraction>): Extraction => ({ id: 'ext_1', revision: 1, fileId: 'f_1', status: 'done', outcome: 'review', floor: 0.8, ...over });

test('a field under the floor is named with its confidence and the floor', () => {
  const r = read({ needsReview: ['notice_no'], fields: { notice_no: field(0.72) } });
  assert.equal(waitReason(r), 'notice_no was read with 72% confidence, under the 80% floor');
});

test('a rejected field names the rule, and a missing one says it was not found', () => {
  const r = read({ needsReview: ['ssn', 'due'], fields: { ssn: field(0, { value: null, rejected: 'masked' }), due: field(null, { value: null }) } });
  assert.equal(waitReason(r), 'ssn broke a rule (masked); due was not found');
});

test('a read nothing marked for a check has no reason to wait', () => {
  assert.equal(waitReason(read({ outcome: 'ok', needsReview: [], fields: { a: { ...field(0.96), needsReview: false } } })), null);
  assert.equal(waitReason(null), null);
});

test('a type Detect could not tell says so', () => {
  assert.equal(waitReason(read({ outcome: 'review', needsReview: ['documentType'], fields: {} })), 'the file matched none of the team’s document types');
});

test('the header names the newest read when nothing was saved on the file', () => {
  assert.equal(readBadge(null, read({ outcome: 'ok', proposal: { name: 'Tax levy notice', fields: [] } })), 'Fields proposed · not saved as a type');
  assert.equal(readBadge(null, read({ outcome: 'ok', text: 'NOTICE', pages: [] })), 'Read as full text');
  assert.equal(readBadge(null, null), null);
  // Full text records no read: the saved text alone names it, after a reload as well.
  assert.equal(readBadge(null, null, true), 'Read as full text');
  assert.equal(readBadge(null, read({ outcome: 'ok', proposal: { name: 'Levy', fields: [] } }), true), 'Fields proposed · not saved as a type');
  // A read saved on the file is shown as Read as shows it.
  assert.equal(readBadge({ typeId: 't', typeName: null, templateId: null, version: 1, path: 'model', fieldsToCheck: 0, extractionId: 'e', readAt: '' }, read({})), null);
});

// A corrected value goes to the server as `inputs.edited`; the server rejects the text "false" for a true-or-false field.
const corrections = (type: string, texts: string[]): unknown[] => {
  const doc: DocumentRead = {
    fileId: 'f_1', fileName: null, floor: 0.8, editable: true, corrected: null,
    schema: [{ key: 'flag', label: 'Flag', type, required: false }],
    records: texts.map(() => ({ values: { flag: null }, fields: {} })),
  };
  const edits = Object.fromEntries(texts.map((t, i) => [i, { flag: t }]));
  return correctedRecords(doc, edits).map((r) => r.values.flag);
};

test('a true-or-false field corrected to false, No or True is sent as a real false or true', () => {
  assert.deepEqual(corrections('boolean', ['false', 'No', 'True']), [false, false, true]);
});

test('a true-or-false field typed with a word that is neither is not turned into false', () => {
  assert.deepEqual(corrections('boolean', ['maybe']), ['maybe']);
});

test('a text field corrected to the word false stays the text false', () => {
  assert.deepEqual(corrections('string', ['false', 'No']), ['false', 'No']);
});

test('a value typed into a form names its form field, and a value read from a page keeps its quote', () => {
  assert.equal(citationSource({ page: 1, quote: null, kind: 'form_field', name: 'Full name' }), 'Form field: Full name');
  assert.equal(citationSource({ page: 2, quote: 'PL-90385217' }), 'PL-90385217');
  assert.equal(citationSource({ page: 1, quote: null }), null);
  assert.equal(citationSource(null), null);
});

test('a typed amount is read as the server reads it, in full when it is written short', () => {
  const money = { key: 'limit', type: 'money' } as Parameters<typeof typed>[0];
  // One table for both: packages/ops_extract/tests/test_short_amounts.py holds the server to it.
  const cases = JSON.parse(readFileSync(new URL('../../../../packages/contracts/amount-cases.json', import.meta.url), 'utf8')) as {
    money: [string, number | null, number][];
    currencyWords: string[];
    beforeWords: string[];
    currencySigns: string;
    dollarCountries: string[];
    thousandths: string[];
    scales: Record<string, number>;
    shortForms: string[];
  };
  assert.deepEqual(cases.money.map(([text]) => [text, typed(money, text)]), cases.money.map(([text, value]) => [text, value ?? text]));
  const lists = { currencyWords: [...CURRENCY_WORDS].sort(), beforeWords: [...BEFORE_WORDS].sort(), currencySigns: CURRENCY_SIGNS, dollarCountries: [...DOLLAR_COUNTRIES].sort(), thousandths: [...THOUSANDTHS].sort(), scales: SCALES, shortForms: SHORT_FORMS };
  assert.deepEqual(lists, { currencyWords: cases.currencyWords, beforeWords: cases.beforeWords, currencySigns: cases.currencySigns, dollarCountries: cases.dollarCountries, thousandths: cases.thousandths, scales: cases.scales, shortForms: cases.shortForms });
});

test('a text that is no amount is named before it is saved, and an amount or an emptied field is not', () => {
  const doc = { schema: [{ key: 'total', label: 'Total', type: 'money' }, { key: 'fee', label: 'Fee', type: 'money' }, { key: 'note', label: 'Note', type: 'text' }] } as DocumentRead;
  assert.equal(amountsBlock(doc, { 0: { total: '1,284.10 DR', fee: '45.20 CR', note: 'see 3 Mrd' } }), 'Type Total as an amount first, such as 1250.50.');
  assert.equal(amountsBlock(doc, { 0: { total: '1.250' }, 1: { fee: '12 months' } }), 'Type Total and Fee as amounts first, such as 1250.50.');
  assert.equal(amountsBlock(doc, { 0: { total: '', fee: '1 500,00 zł' } }), undefined);
});
