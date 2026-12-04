// readFrames by failure mode: an event the SDK has no type for must reach the caller as an unknown frame, never an
// error, and the stream goes on to the next event.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { readFrames } from '../dist/frames.js';

test('an unknown event arrives as an unknown frame and the typed frames after it still read', async () => {
  const plan = { event: 'plan', runId: 'run_1', seq: 1, data: { title: 'Check the file', steps: [{ title: 'Read', status: 'doing' }], revision: 0 } };
  const later = { event: 'later_thing', runId: 'run_1', seq: 2, data: { anything: true } };
  const mode = { event: 'mode', runId: 'run_1', seq: 3, data: { mode: 'plan', step: 1 } };
  async function* sse() {
    for (const env of [plan, later, mode]) yield { event: env.event, data: env };
  }
  const got = [];
  for await (const f of readFrames(sse())) got.push(f);
  assert.deepEqual(got.map((f) => f.kind ?? f.event), ['plan', 'unknown', 'mode']);
  assert.deepEqual([got[1].event, got[1].seq, got[1].raw.data], ['later_thing', 2, { anything: true }]);
  assert.equal(got[0].data.steps[0].title, 'Read');
});
