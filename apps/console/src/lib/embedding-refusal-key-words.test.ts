import assert from 'node:assert/strict';
import { test } from 'node:test';

import { embeddingRefusal, refusalWhy } from './embedding-refusal.ts';

// models-service answers a refused embedding key with 401 invalid_key; the Test panel's trace printed that code to
// every reader as "the embedding model refused (invalid_key)".
const KEY_CODES = ['invalid_key', 'key_revoked', 'key_expired', 'key_not_registered', 'key_budget_exhausted'];

test('a refused embedding key is explained in words and the code never reaches the reader', () => {
  for (const code of KEY_CODES) {
    const why = refusalWhy(code);
    assert.ok(!why.includes(code), `${code} is shown raw: "${why}"`);
    assert.ok(!embeddingRefusal(code).includes(code), `${code} is shown raw in the lane banner`);
    assert.match(why, /key/i, `${code} does not say the key is the problem: "${why}"`);
    assert.match(why, /admin/i, `${code} does not say who fixes it: "${why}"`);
  }
});
