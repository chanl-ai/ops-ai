import assert from 'node:assert/strict';
import { test } from 'node:test';

import { runHref } from './run-href.ts';

test("a workflow step's call opens the run it was made in, not its workflow", () => {
  assert.equal(runHref({ runId: 'wfrun_1' }), '/build/runs/wfrun_1');
});

test("an agent's call in a chat opens the chat", () => {
  assert.equal(runHref({ runId: 'th_1' }), '/chat/th_1');
});

test('a call made outside a run and a chat opens nothing', () => {
  assert.equal(runHref({ runId: '' }), undefined);
});
