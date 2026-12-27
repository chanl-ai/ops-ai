import assert from 'node:assert/strict';
import { test } from 'node:test';

import { refusalClause } from '../../lib/model-refusals.ts';

import { stepReason } from './skip-reason.ts';

test('a model step skipped because the provider could not be reached says so, and differs from one that was slow', () => {
  assert.equal(refusalClause('provider_unreachable'), 'the model provider could not be reached');
  assert.equal(stepReason('model_unavailable: provider_unreachable'), 'the model provider could not be reached');
  assert.notEqual(stepReason('model_unavailable: provider_timeout'), stepReason('model_unavailable: provider_unreachable'));
});

test('a code the console does not word keeps its code in brackets, so nothing the service said is hidden', () => {
  assert.equal(refusalClause('something_new'), undefined);
  assert.equal(stepReason('model_unavailable: something_new'), 'the model did not answer (something_new)');
  assert.equal(stepReason('model_unavailable'), 'the model did not answer (unavailable)');
});
