import assert from 'node:assert/strict';
import { test } from 'node:test';

import { showsDeleted } from './deleted.ts';

test('a document deleted elsewhere stays on screen only while words typed in it are not stored', () => {
  assert.equal(showsDeleted(true, false), true);
  assert.equal(showsDeleted(true, true), false);
  assert.equal(showsDeleted(false, false), false);
});
