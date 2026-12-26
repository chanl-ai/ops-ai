import assert from 'node:assert/strict';
import { test } from 'node:test';

import { riskAreaView } from './risk-gate.ts';

// With the area off there is nothing to find; with it on, a member is told they lack access rather than shown a 404.
test('the area is not found with the flag off, and refused with the flag on to someone who cannot manage access', () => {
  assert.equal(riskAreaView('off', true), 'missing');
  assert.equal(riskAreaView('on', false), 'forbidden');
  assert.equal(riskAreaView('on', true), 'show');
});

test('a flag that is off is not found without waiting for permissions, and nothing shows while either answer loads', () => {
  assert.equal(riskAreaView('off', undefined), 'missing');
  assert.equal(riskAreaView('loading', true), 'loading');
  assert.equal(riskAreaView('on', undefined), 'loading');
});
