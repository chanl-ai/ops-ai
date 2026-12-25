// The skill page saves itself, so a change must survive the save landing and a reload after someone else saved first.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { carriedAfterSave, canSend, sameValue, type AutosaveState } from './autosave.ts';

const idle: AutosaveState = { waiting: '{"text":"b"}', enabled: true, paused: false, saving: false, stale: null, failed: null };

test('text typed while a save is in flight is still on the page when the saved version arrives', () => {
  const sent = { name: 'Refunds', text: 'step one' };
  const typedSince = { name: 'Refunds', text: 'step one\nstep two' };
  const arrived = { name: 'Refunds', text: 'step one' };
  assert.deepEqual(carriedAfterSave(sent, typedSince, arrived), typedSince);
});

test('nothing is carried when nothing was typed since the save was sent', () => {
  const sent = { name: 'Refunds', text: 'step one' };
  assert.equal(carriedAfterSave(sent, { ...sent }, { ...sent, name: 'Refunds v2' }), null);
});

test('a change refused as stale is sent again after the reload, and not before', () => {
  assert.equal(canSend({ ...idle, stale: 'Dana saved v4 a minute ago.' }), false);
  assert.equal(canSend({ ...idle, paused: true }), false);
  assert.equal(canSend(idle), true);
});

test('a change that failed is not retried until it changes', () => {
  assert.equal(canSend({ ...idle, failed: idle.waiting }), false);
  assert.equal(canSend({ ...idle, failed: '{"text":"a"}' }), true);
});

const UNTIL_A_RANGE_EQUALS_ITSELF_WITH_A_DEFAULT = 'until a temperature range with no default is the same value as that range with one';

// The service answers every saved temperature range with a default beside it; a draft whose Default is empty holds none.
test('a temperature range with no default is the same value as that range with any default', { todo: UNTIL_A_RANGE_EQUALS_ITSELF_WITH_A_DEFAULT }, () => {
  assert.equal(sameValue({ min: 0, max: 1 }, { min: 0, max: 1, default: 0 }), true);
  assert.equal(sameValue({ min: 0.2, max: 0.9, default: 0.7 }, { min: 0.2, max: 0.9 }), true);
  // The range sits inside the caller limits, which the page compares whole.
  const limits = { allowedModels: ['fast'], callersMayAddInstructions: true };
  assert.equal(sameValue({ ...limits, temperature: { min: 0, max: 1 } }, { ...limits, temperature: { max: 1, default: 0.7, min: 0 } }), true);
  assert.equal(sameValue({ limits: { ...limits, temperature: { min: 0, max: 1, default: 0 } } }, { limits: { ...limits, temperature: { min: 0, max: 1 } } }), true);
});

test('two defaults, two ranges, and any other object with a key missing still differ', () => {
  assert.equal(sameValue({ min: 0, max: 1, default: 0 }, { min: 0, max: 1, default: 0.4 }), false);
  assert.equal(sameValue({ limits: { temperature: { min: 0, max: 1, default: 0 } } }, { limits: { temperature: { min: 0, max: 1, default: 0.4 } } }), false);
  assert.equal(sameValue({ min: 0, max: 1 }, { min: 0.2, max: 1, default: 0.2 }), false);
  assert.equal(sameValue({ min: 0, max: 1 }, { min: 0, max: 0.9, default: 0 }), false);
  assert.equal(sameValue({ limits: { temperature: { min: 0, max: 1 } } }, { limits: {} }), false);
  // Not a range: a missing key is a difference.
  assert.equal(sameValue({ a: 1 }, { a: 1, b: 2 }), false);
  assert.equal(sameValue({ ceilingUsd: 5 }, { ceilingUsd: 5, defaultUsd: 5 }), false);
  assert.equal(sameValue({ min: 0, max: 1 }, { min: 0, max: 1, step: 0.1 }), false);
  assert.equal(sameValue({ min: 'a', max: 'z' }, { min: 'a', max: 'z', default: 'm' }), false);
  // Key order aside, the same range is the same value.
  assert.equal(sameValue({ min: 0, max: 1, default: 0.4 }, { default: 0.4, max: 1, min: 0 }), true);
});
