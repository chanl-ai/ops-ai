import assert from 'node:assert/strict';
import { test } from 'node:test';

import { embeddingRefusal } from './embedding-refusal.ts';

// A base whose model refused showed a blank model and "0 of N embedded", which reads as work in progress.
test('a missing embedding alias says meaning search cannot run and who fixes it', () => {
  const said = embeddingRefusal('alias_not_found');
  assert.match(said, /no embedding model/);
  assert.match(said, /admin/);
});

test('an unknown refusal still says meaning search is off, with its code', () => {
  assert.match(embeddingRefusal('provider_error'), /provider_error/);
});
