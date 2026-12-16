import assert from 'node:assert/strict';
import { test } from 'node:test';

import { loopKindsToShow } from './loop-kinds.ts';

const KINDS = [
  { kind: 'auto', available: true },
  { kind: 'workflow', available: false },
  { kind: 'supervisor', available: true },
  { kind: 'long_running', available: false },
];

// The Loop tab listed Fixed workflow greyed as "a later release", which showed a deck viewer a feature that is not there.
test('a loop kind that cannot run here is not offered', () => {
  assert.deepEqual(loopKindsToShow(KINDS, 'auto').map((k) => k.kind), ['auto', 'supervisor']);
});

// An agent saved with a kind this install cannot run keeps its card, or the radio group would show nothing chosen.
test('the kind an agent already holds stays listed even when it cannot run', () => {
  assert.deepEqual(loopKindsToShow(KINDS, 'workflow').map((k) => k.kind), ['auto', 'workflow', 'supervisor']);
});
