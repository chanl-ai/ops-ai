// The knowledge helpers, by failure mode, against a fake fetch: a pushed item loses the address a citation links to.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { OpsAI } from '../dist/index.js';

const ok = (data) => new Response(JSON.stringify({ success: true, data }), { status: 200 });
const client = (handler) =>
  new OpsAI({ apiKey: 'ok_test', baseUrl: 'https://ops.test', team: 'team_a', fetch: async (url, init) => handler(new URL(url), init ?? {}) });

test('a pushed item carries its url', async () => {
  let seen;
  const ops = client((url, init) => { seen = { url, init }; return ok({ outcome: 'created', item: { id: 'itm_1' } }); });
  const url = 'https://clinic.example/visits/missed';
  await ops.knowledge.push('src_1', 'visits/missed', { title: 'Missed visits', text: 'A missed visit is charged 20.00.', url });
  assert.equal(seen.url.pathname, '/api/kb/v1/sources/src_1/items');
  assert.deepEqual(JSON.parse(seen.init.body), { name: 'visits/missed', title: 'Missed visits', text: 'A missed visit is charged 20.00.', url });
});
