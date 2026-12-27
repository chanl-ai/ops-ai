// `ops.agent(id)` keeps one conversation going, `ops.agents.find(name)` answers every match, and `applySpec` refuses a
// name two agents share instead of picking one.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { AmbiguousName, OpsAI } from '../dist/index.js';

const ok = (data, status = 200) => new Response(JSON.stringify({ success: true, data }), { status });
const rows = [
  { id: 'ag1', name: 'Dispute Desk' },
  { id: 'ag2', name: 'Dispute Desk' },
  { id: 'ag3', name: 'Dispute Desk Helper' },
];

function stack() {
  const created = [];
  const streamed = [];
  const writes = [];
  const ops = new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 't', maxRetries: 0,
    fetch: async (url, init = {}) => {
      const u = new URL(url); u.pathname = u.pathname.replace(/^\/api\/agents/, '');
      const method = init.method ?? 'GET';
      if (method !== 'GET' && !u.pathname.includes('/runs/stream') && u.pathname !== '/v1/threads') writes.push(`${method} ${u.pathname}`);
      if (u.pathname === '/v1/agents') return ok({ data: rows, pagination: { page: 1, hasNext: false } });
      if (u.pathname === '/v1/threads') { created.push(JSON.parse(init.body)); return ok({ threadId: 'th1' }, 201); }
      if (u.pathname.includes('/runs/stream')) {
        streamed.push(u.pathname);
        return new Response(`event: message\ndata: ${JSON.stringify({ reply: `answer ${streamed.length}` })}\n\n`, { headers: { 'content-type': 'text/event-stream' } });
      }
      return new Response(JSON.stringify({ success: false, error: { code: 'not_found', message: u.pathname } }), { status: 404 });
    },
  });
  return { ops, created, streamed, writes };
}

test('a handle asks again on its thread, find answers every match, and applySpec refuses a shared name', async () => {
  const { ops, created, streamed, writes } = stack();
  const agent = ops.agent('ag1');
  assert.equal(String(await agent('first question')), 'answer 1');
  assert.equal(String(await agent('second question')), 'answer 2');
  assert.deepEqual(created, [{ graph: 'agent:ag1' }]);
  assert.equal(new Set(streamed).size, 1);
  assert.ok(streamed[0].includes('th1'), streamed[0]);

  assert.deepEqual((await ops.agents.find('Dispute Desk')).map((a) => a.id), ['ag1', 'ag2']);
  assert.deepEqual(await ops.agents.find('Nobody'), []);

  const err = await ops.agents.applySpec({ apiVersion: 'ops.ai/v2', name: 'Dispute Desk', role: 'Answers card disputes.' }).catch((e) => e);
  assert.ok(err instanceof AmbiguousName, String(err));
  assert.deepEqual(writes, []);
});
