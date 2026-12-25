// A run's card over time, by failure mode: a card left open asks for ever; a card drawn again while another reply
// streams gets a new interval at every render, so its timer starts over each time and it never reads its run; a call
// that repeats the one that started a run is drawn as a completed call beside it.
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

test('an open card keeps one interval between renders, changing it only a few times', () => {
  const pollMs = 3_000;
  const second = 1_000;
  const minute = 60 * second;
  // Two renders a second apart, well after the first minute: a new value restarts the query's timer.
  assert.equal(readAgainIn(pollMs, 10 * minute + second), readAgainIn(pollMs, 10 * minute));
  const seen: number[] = [];
  for (let openForMs = 0; openForMs < FOLLOW_MS; openForMs += second) {
    const every = readAgainIn(pollMs, openForMs);
    assert.equal(typeof every, 'number', `no reading at ${openForMs} ms`);
    const last = seen.at(-1) ?? pollMs;
    assert.ok(Number(every) >= last, `${every} ms at ${openForMs} ms, after ${last} ms`);
    if (every !== seen.at(-1)) seen.push(Number(every));
  }
  assert.ok(seen.length <= 5, `${seen.length} intervals over the time a card is followed`);
  assert.equal(readAgainIn(pollMs, FOLLOW_MS + second), false);
});

test('a call that repeats the one that started a run is not drawn', () => {
  const started = { id: 'c1', name: 'workflow__customer_summary', server: 'workflows', output: { runId: 'wfrun_1', status: 'queued' } };
  const repeat = { id: 'c2', name: 'workflow__customer_summary', server: 'workflows', output: { repeatOf: 'c1' } };
  assert.deepEqual(orderReply([started, repeat], [], () => false), orderReply([started], [], () => false));
});
