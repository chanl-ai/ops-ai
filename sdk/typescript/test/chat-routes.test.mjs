// The chat layer calls only routes the API description documents: none under /v1/chat, and each one is the
// generated operation of the same method and path.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CHAT_OPERATIONS } from '../dist/chat.js';
import { OpsAI } from '../dist/index.js';
import { agentsOperations } from '../dist/generated/agents-operations.js';

test('every chat call is a documented operation', () => {
  const documented = new Set(Object.values(agentsOperations).map((o) => `${o.method} ${o.path}`));
  const ops = Object.entries(CHAT_OPERATIONS);
  assert.deepEqual(ops.filter(([, o]) => o.path.startsWith('/v1/chat/')).map(([n]) => n), []);
  assert.deepEqual(ops.filter(([, o]) => !documented.has(`${o.method} ${o.path}`)).map(([n]) => n), []);
  assert.ok(ops.length > 0);
});

test('a card is decided under its own name', async () => {
  const messages = [
    { id: 'm1', widgets: [{ id: 'w_old', kind: 'approval', state: 'approved', approvalId: 'step1' }] },
    { id: 'm2', widgets: [{ id: 'w_new', kind: 'approval', state: 'pending', approvalId: 'step2' }] },
  ];
  const sent = [];
  const ops = new OpsAI({
    apiKey: 'ok_t',
    baseUrl: 'https://ops.test',
    team: 'team_a',
    fetch: async (url, init = {}) => {
      if (init.method === 'POST') sent.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ success: true, data: { id: 'th_1', messages } }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    },
  });
  for (const card of ['w_old', 'w_new', 'w_gone']) await ops.chat.act('th_1', 'm', card, { decision: 'approved' });
  assert.deepEqual(sent.map((b) => b.approvalId), ['step1', 'step2', 'w_gone']);
});

test('a decision keeps the approval the caller names', async () => {
  const messages = [{ id: 'm1', widgets: [{ id: 'w_new', kind: 'approval', state: 'pending', approvalId: 'step2' }] }];
  const sent = [];
  const ops = new OpsAI({
    apiKey: 'ok_t',
    baseUrl: 'https://ops.test',
    team: 'team_a',
    fetch: async (url, init = {}) => {
      if (init.method === 'POST') sent.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ success: true, data: { id: 'th_1', messages } }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    },
  });
  await ops.chat.act('th_1', 'm', 'w_new', { decision: 'approved', approvalId: 'step1' });
  assert.deepEqual(sent.map((b) => b.approvalId), ['step1']);
});
