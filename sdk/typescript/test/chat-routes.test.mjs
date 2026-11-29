// The chat layer calls only routes the API description documents: none under /v1/chat, and each one is the
// generated operation of the same method and path.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CHAT_OPERATIONS } from '../dist/chat.js';
import { agentsOperations } from '../dist/generated/agents-operations.js';

test('every chat call is a documented operation', () => {
  const documented = new Set(Object.values(agentsOperations).map((o) => `${o.method} ${o.path}`));
  const ops = Object.entries(CHAT_OPERATIONS);
  assert.deepEqual(ops.filter(([, o]) => o.path.startsWith('/v1/chat/')).map(([n]) => n), []);
  assert.deepEqual(ops.filter(([, o]) => !documented.has(`${o.method} ${o.path}`)).map(([n]) => n), []);
  assert.ok(ops.length > 0);
});
