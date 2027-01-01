// Unit test because: a walk does not see what a test search sends or what Save writes.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { testOptions as t } from './test-options.ts';

const saved = { threshold: 0.5, meaningThreshold: 0.38 };
const start = t.start(saved);

test('a test search sends the question and only what was changed; a floor is lowered only by a person who may edit the base', () => {
  assert.deepEqual(t.body('  what is the limit?  ', start, saved), { question: 'what is the limit?' });
  const lowered = { ...start, collection: 'Limits', threshold: 0.2, meaningThreshold: 0.6 };
  assert.deepEqual(t.body('q', lowered, saved), { question: 'q', collection: 'Limits', meaningThreshold: 0.6 });
  assert.deepEqual(t.body('q', lowered, { ...saved, free: true }), { question: 'q', collection: 'Limits', trial: { threshold: 0.2, meaningThreshold: 0.6 } });
});

test('saving a test search writes the changed settings, never the narrowing, the agent or the answer', () => {
  const options = { ...start, agentId: 'agent-1', collection: 'Limits', answer: false, limit: 4 };
  assert.deepEqual(t.settingsPatch(options, { ...saved, free: true }), { retrieval: { chunkLimit: 4 } });
});
