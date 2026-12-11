import assert from 'node:assert/strict';
import { test } from 'node:test';

import { cardState } from './document-card-state.ts';

test('a card that failed to load is an error state, never an absent card', () => {
  assert.equal(cardState({ isPending: false, isError: true }), 'error');
  assert.equal(cardState({ isPending: false, isError: true, data: { status: 'done' } }), 'error');
});

test('a card with no data yet loads, one with a reason says none and one written is done', () => {
  assert.equal(cardState({ isPending: true, isError: false }), 'loading');
  assert.equal(cardState({ isPending: false, isError: false, data: { status: 'none' } }), 'none');
  assert.equal(cardState({ isPending: false, isError: false, data: { status: 'done' } }), 'done');
});
