import assert from 'node:assert/strict';
import { test } from 'node:test';

import { settingDefaultLabel } from './setting-default-label.ts';

const choices = [
  { value: 'fast', title: 'Fast' },
  { value: '1', title: 'Once' },
];

test('a default that is a per-team map is never printed as an object', () => {
  // Four document policies (readingTier, extractRetries, extractAfterRetry, confirmNeedsRequired) serve `{}` as the
  // default of a choice, which printed as "Default: [object Object]".
  assert.equal(settingDefaultLabel({}, choices), 'Not set');
  assert.equal(settingDefaultLabel({ team_ops: 'fast' }), 'Not set');
});

test('a default that is one of the choices reads as that choice', () => {
  assert.equal(settingDefaultLabel('fast', choices), 'Fast');
  assert.equal(settingDefaultLabel(1, choices), 'Once');
  assert.equal(settingDefaultLabel('other', choices), 'other');
});

test('a switch, an empty value and a list read as words', () => {
  assert.equal(settingDefaultLabel(true), 'On');
  assert.equal(settingDefaultLabel(false), 'Off');
  assert.equal(settingDefaultLabel(null), 'None');
  assert.equal(settingDefaultLabel([]), 'None');
  assert.equal(settingDefaultLabel(['a', 'b']), 'a, b');
});
