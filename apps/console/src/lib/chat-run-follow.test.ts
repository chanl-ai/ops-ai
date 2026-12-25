// A run's card over time, by failure mode: a card left open asks for ever; a call that repeats the one that started a
// run is drawn as a completed call beside it.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { FOLLOW_MS, readAgainIn } from './chat-run.ts';
import { orderReply } from './reply-order.ts';

test('an open card reads its run less often over time and stops', () => {
  assert.equal(readAgainIn(3_000, 0), 3_000);
  assert.ok(Number(readAgainIn(3_000, FOLLOW_MS / 2)) > 3_000);
  assert.equal(readAgainIn(3_000, FOLLOW_MS), false);
  assert.equal(readAgainIn(false, 0), false);
});

test('a call that repeats the one that started a run is not drawn', () => {
  const started = { id: 'c1', name: 'workflow__customer_summary', server: 'workflows', output: { runId: 'wfrun_1', status: 'queued' } };
  const repeat = { id: 'c2', name: 'workflow__customer_summary', server: 'workflows', output: { repeatOf: 'c1' } };
  assert.deepEqual(orderReply([started, repeat], [], () => false), orderReply([started], [], () => false));
});
