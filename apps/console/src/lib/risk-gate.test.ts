import assert from 'node:assert/strict';
import { test } from 'node:test';

import { riskAreaView } from './risk-gate.ts';

// A member typed /risk and saw a 403 error state, while the same page with the flag off is not found. Platform-service
// refuses the data routes with 403 to a person who cannot manage access; the page reads as absent, as with the flag off.
test('a member who cannot manage access sees the same not-found view as with the flag off', () => {
  assert.equal(riskAreaView('on', false), riskAreaView('off', true));
  assert.equal(riskAreaView('on', false), 'missing');
});

test('the area shows only with the flag on and the access.manage cell held', () => {
  assert.equal(riskAreaView('on', true), 'show');
});

test('a flag that is off is not found without waiting for permissions, and nothing shows while either answer loads', () => {
  assert.equal(riskAreaView('off', undefined), 'missing');
  assert.equal(riskAreaView('loading', true), 'loading');
  assert.equal(riskAreaView('on', undefined), 'loading');
});
