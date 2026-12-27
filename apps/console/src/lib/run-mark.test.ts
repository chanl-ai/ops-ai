import assert from 'node:assert/strict';
import { test } from 'node:test';

import { RUN_MARK_LABEL, runMarkFor } from './run-mark.ts';

test('a step withdrawn by a cancel reads Withdrawn on the run canvas, not Running', () => {
  const mark = runMarkFor('withdrawn', 'cancelled');
  assert.equal(mark, 'withdrawn');
  assert.equal(RUN_MARK_LABEL[mark], 'Withdrawn');
});
