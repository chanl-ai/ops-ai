import assert from 'node:assert/strict';
import { test } from 'node:test';

import { sameAnswer } from './same-answer.ts';

test('the base answer is hidden when it says what the agent said, markers and spacing aside', () => {
  assert.equal(sameAnswer('The late fee is 25 dollars [1].', 'The late fee is  25 dollars [2].'), true);
  assert.equal(sameAnswer('The late fee is 25 dollars [1].', 'The late fee is 30 dollars [1].'), false);
  assert.equal(sameAnswer(undefined, 'The late fee is 25 dollars [1].'), false);
});
