// Credentials are explicit: a client made with none refuses, even in a shell whose OPS_* variables would once have
// signed it in. A client that brings its own fetch (the console's identity layer) carries its credential there.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MissingCredential, OpsAI } from '../dist/index.js';

test('a client with no credential refuses, whatever OPS_* variables hold', () => {
  process.env.OPS_API_KEY = 'ok_env';
  process.env.OPS_TOKEN = 't_env';
  process.env.OPS_BASE_URL = 'https://ops.test';
  try {
    assert.throws(() => new OpsAI({ baseUrl: 'https://ops.test' }), MissingCredential);
    assert.throws(() => new OpsAI(), MissingCredential);
    assert.throws(() => new OpsAI({ apiKey: 'ok_given' }), /baseUrl/);
    assert.doesNotThrow(() => new OpsAI({ baseUrl: 'https://ops.test', fetch: async () => new Response('{}') }));
  } finally {
    delete process.env.OPS_API_KEY;
    delete process.env.OPS_TOKEN;
    delete process.env.OPS_BASE_URL;
  }
});
