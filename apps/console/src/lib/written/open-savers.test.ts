import assert from 'node:assert/strict';
import { test } from 'node:test';

import { afterSaving, holdOpen, NOT_SAVED } from './open-savers.ts';

test('an action on a document waits for what was typed, and does not run when that cannot be saved', async () => {
  const done: string[] = [];
  let stores = true;
  const close = holdOpen('doc-1', async () => {
    await new Promise((later) => setTimeout(later, 5));
    done.push(stores ? 'saved' : 'refused');
    return stores;
  });
  const undo = () => afterSaving('doc-1', async () => done.push('undone'));
  await undo();
  assert.deepEqual(done.splice(0), ['saved', 'undone']);
  stores = false;
  await assert.rejects(undo, { message: NOT_SAVED });
  assert.deepEqual(done.splice(0), ['refused']);
  // Closed, the document holds nothing back.
  close();
  await undo();
  assert.deepEqual(done, ['undone']);
});
