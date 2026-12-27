import assert from 'node:assert/strict';
import { test } from 'node:test';

import { defaultRunMode, type RunMode } from './run-mode.ts';

// A test run needs workflows.edit (a builder); a live run needs workflows.run and a live, unpaused version.
type Who = { canTest: boolean; canLive: boolean };
const openOn = defaultRunMode as (who: Who) => RunMode;

test('a builder opens the start dialog on Test even when a live version is ready', () => {
  assert.equal(openOn({ canTest: true, canLive: true }), 'test');
});

test('a person who may run but not edit opens the start dialog on Live, the only mode they can start', () => {
  assert.equal(openOn({ canTest: false, canLive: true }), 'live');
});
