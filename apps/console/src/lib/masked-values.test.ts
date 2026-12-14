import assert from 'node:assert/strict';
import { test } from 'node:test';

import { shownMasked } from './masked-values.ts';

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

test('a text that is the name of an object method is not read as a masking token', () => {
  assert.deepEqual(shownMasked({ note: 'constructor', other: 'toString', raw: '[phone]' }), { note: 'constructor', other: 'toString', raw: 'Hidden' });
});
