import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { inlinePattern, inputShown, shownMasked } from './masked-values.ts';

// The one list of what the services write in place of personal data is ops_pii's, read here from its source, so a token
// added there without a word fails here instead of showing as a bracket in a card.
const OPS_PII = new URL('../../../../packages/ops_pii/src/ops_pii/__init__.py', import.meta.url);
const PLACEHOLDERS = [...(/^PLACEHOLDERS = \((.*)\)$/m.exec(readFileSync(OPS_PII, 'utf8'))?.[1] ?? '').matchAll(/"([^"]+)"/g)].map((m) => m[1]);

test('every token the masker writes has a word, whole and inside a sentence', () => {
  assert.ok(PLACEHOLDERS.length >= 7, `read ${PLACEHOLDERS.length} placeholders from ops_pii`);
  for (const token of PLACEHOLDERS) {
    assert.equal(shownMasked(token), 'Hidden', `${token} alone`);
    assert.ok(!shownMasked(`Call ${token} today`).includes('['), `${token} in a sentence`);
  }
});

test('a form and a button keep the tokens the services wrote, which is what a submit and a reply send back', () => {
  const form = {
    kind: 'form',
    description: 'Send the quote to [email]',
    fields: [{ key: 'phone', label: 'Phone', value: '[phone]' }],
    values: { phone: '[phone]' },
  };
  assert.deepEqual(shownMasked(form), { ...form, description: 'Send the quote to (email hidden)' });
  const plan = { type: 'plan', title: 'Call [phone]', action: { label: 'Email Dana', reply: 'Email [email] the quote' } };
  assert.deepEqual(shownMasked(plan), { ...plan, title: 'Call (phone hidden)' });
  assert.deepEqual(inputShown('[phone]'), { value: '', placeholder: 'Hidden' });
  assert.deepEqual(inputShown('(415) 555-0134'), { value: '(415) 555-0134' });
});

test('a masked value on a card or in a tool input reads as hidden in words, never as a bracket token', () => {
  const call = {
    id: 'call_1',
    input: { caseId: '5003000000D8cuIAAR', phone: '[phone]', contacts: ['[email]', 'Dana'], ssnLast4: '[SSN]', taxId: '[tax ID]' },
    output: { Subject: 'Call [phone] or write to [email] about card ending ••••', total: 3 },
  };
  assert.deepEqual(shownMasked(call), {
    id: 'call_1',
    input: { caseId: '5003000000D8cuIAAR', phone: 'Hidden', contacts: ['Hidden', 'Dana'], ssnLast4: 'Hidden', taxId: 'Hidden' },
    output: { Subject: 'Call (phone hidden) or write to (email hidden) about card ending ••••', total: 3 },
  });
});

test('the text of a markdown link is left alone, and a token beside it is still worded', () => {
  const link = '[account](https://app.example/accounts/42)';
  assert.equal(shownMasked(link), link);
  assert.equal(shownMasked(`Open the ${link}, then call [phone]`), `Open the ${link}, then call (phone hidden)`);
});

test('a token is matched as it is written, whatever regex characters it holds', () => {
  // A backslash would read as an escape ("\b" a word boundary), and a dot, plus or bracket as pattern syntax.
  const found = 'see [a\\b], [x.y], [p+q] and [xzy], [pq]'.match(inlinePattern(['[a\\b]', '[x.y]', '[p+q]']));
  assert.deepEqual(found, ['[a\\b]', '[x.y]', '[p+q]']);
});

test('a text that is the name of an object method is not read as a masking token', () => {
  assert.deepEqual(shownMasked({ note: 'constructor', other: 'toString', raw: '[phone]' }), { note: 'constructor', other: 'toString', raw: 'Hidden' });
});
