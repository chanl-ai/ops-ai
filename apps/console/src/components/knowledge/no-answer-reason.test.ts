import assert from 'node:assert/strict';
import { test } from 'node:test';

import { noAnswerReason } from './no-answer-reason.ts';

test('a decline with pieces says the pieces did not support an answer, not that nothing passed', () => {
  assert.match(noAnswerReason(3), /did not support an answer/);
  assert.doesNotMatch(noAnswerReason(3), /floors/);
  assert.match(noAnswerReason(0), /Nothing in this base matched the question closely enough.*weaker matches/);
  assert.match(noAnswerReason(3), /Add a document/);
});
