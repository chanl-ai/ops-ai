// The canvas undo: a change is taken back and put again in order, and text typed in a step survives an undo.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { emptyHistory, recorded, redone, revised, undone } from './undo-history.ts';

test('changes are taken back newest first, put again in order, and a new change ends redo', () => {
  const h = recorded(recorded(emptyHistory<string>(), 'start'), 'moved', true);
  const first = undone(h, 'tidied')!;
  assert.deepEqual([first.value, first.refit], ['moved', true]);
  const second = undone(first.history, first.value)!;
  assert.deepEqual([second.value, second.refit], ['start', false]);
  assert.equal(undone(second.history, second.value), null);
  const again = redone(second.history, second.value)!;
  assert.equal(again.value, 'moved');
  assert.equal(redone(again.history, again.value)!.value, 'tidied');
  assert.equal(redone(recorded(again.history, again.value), 'deleted'), null);
});

test('text typed after a move stays when the move is taken back', () => {
  const moved = recorded(emptyHistory<{ x: number; name: string }>(), { x: 0, name: 'Note' });
  const typed = revised(moved, (v) => ({ ...v, name: 'Note the limit' }));
  assert.deepEqual(undone(typed, { x: 300, name: 'Note the limit' })!.value, { x: 0, name: 'Note the limit' });
});
