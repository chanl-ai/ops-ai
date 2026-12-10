// The smoke walk's token renewal, cleanup and summary against a fake origin, by failure mode: a token the platform
// refuses after the walk's own invite, a run that throws before it finished, and a stack trace where a reason belongs.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { chatDetail, readDetail, readIsComplete, removals, renewingFetch, sweepStale } from './smoke_support.mjs';

const json = (status, body = {}) => new Response(status === 204 ? null : JSON.stringify(body), { status });

test('a 401 after the invite renews the admin token, updates the shared headers and sends the call again', async () => {
  const headers = { Authorization: 'Bearer old' };
  const seen = [];
  const plainFetch = async (_url, init) => {
    seen.push(init.headers.Authorization);
    return init.headers.Authorization === 'Bearer new' ? json(200, { data: { id: 'th_1' } }) : json(401, { error: { code: 'permissions_changed' } });
  };
  const f = renewingFetch({ plainFetch, headers, renew: async (sent) => ((sent.Authorization = 'Bearer new'), true) });
  const r = await f('https://x/api/agents/chat/threads', { method: 'POST', headers });
  assert.equal(r.status, 200);
  assert.deepEqual(seen, ['Bearer old', 'Bearer new']);
  assert.equal(headers.Authorization, 'Bearer new');
  // The approver's own token is never renewed as the admin's.
  let renewed = 0;
  const g = renewingFetch({ plainFetch: async () => json(401), headers: { Authorization: 'Bearer admin' }, renew: async () => (renewed++, false) });
  assert.equal((await g('https://x/a', { headers: { Authorization: 'Bearer approver' } })).status, 401);
  assert.equal(renewed, 0);
});

test('what a run registered is removed even when the walk threw, newest first, an archived workflow after a 409', async () => {
  const calls = [];
  const lines = [];
  const fetchImpl = async (url, init) => {
    calls.push(`${init.method} ${new URL(url).pathname}`);
    return json(url.endsWith('/definitions/smoke_a1') && init.method === 'DELETE' ? 409 : 204);
  };
  const r = removals({ origin: 'https://x', headers: {}, fetchImpl, log: (l) => lines.push(l) });
  r.add('agent', 'DELETE', '/agents/ag_1');
  r.add('workflow', 'DELETE', '/definitions/smoke_a1');
  await r.run();
  assert.deepEqual(calls, ['DELETE /definitions/smoke_a1', 'POST /definitions/smoke_a1/archive', 'DELETE /agents/ag_1']);
  assert.equal(lines.length, 2);
  assert.ok(lines.every((l) => l.startsWith('REMOVED')));
});

test('the sweep removes earlier runs approvers and agents by their names and leaves every other member', async () => {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    const u = new URL(url);
    calls.push(`${init.method ?? 'GET'} ${u.pathname}`);
    if (u.pathname.endsWith('/members')) return json(200, { data: { data: [{ id: 'm1', email: 'smoke-approver-ab12@example.com' }, { id: 'm2', email: 'smoke-approver-team@corp.example' }] } });
    if (u.pathname.endsWith('/agents')) return json(200, { data: { data: [{ id: 'ag_1', name: 'Smoke zz09' }, { id: 'ag_2', name: 'Smoke tests for billing' }] } });
    return json(204);
  };
  const lines = [];
  const n = await sweepStale({ origin: 'https://x', headers: {}, fetchImpl, log: (l) => lines.push(l) });
  assert.equal(n, 2);
  assert.deepEqual(calls.filter((c) => !c.startsWith('GET')), ['DELETE /api/agents/v1/agents/ag_1', 'POST /api/platform/v1/settings/members/delete']);
});

test('a PDF read passes on the real model when every required field has a value, whatever its wording', () => {
  const read = (status, fields) => ({ data: { status, fields } });
  const keys = ['payer_name', 'amount'];
  assert.equal(readIsComplete(read('done', { payer_name: { value: 'M. Bell' }, amount: { value: { amount: '2000.00', currency: 'CAD' } } }), keys), true);
  // Fails on a read that did not finish, a missing field and an empty value (a model that answered but read nothing).
  assert.equal(readIsComplete(read('failed', { payer_name: { value: 'x' }, amount: { value: 1 } }), keys), false);
  assert.equal(readIsComplete(read('done', { payer_name: { value: 'x' } }), keys), false);
  assert.equal(readIsComplete(read('done', { payer_name: { value: ' ' }, amount: { value: null } }), keys), false);
  assert.equal(readIsComplete({ error: { code: 'invalid_key' } }, keys), false);
});

test('a failed read says the error code, from the extraction or from the refused request', () => {
  assert.deepEqual(readDetail(200, { data: { status: 'failed', error: { code: 'model_unavailable', message: 'x' } } }), {
    http: 200,
    status: 'failed',
    error: 'model_unavailable',
    fields: {},
  });
  assert.equal(readDetail(401, { success: false, error: { code: 'invalid_key' } }).error, 'invalid_key');
  assert.deepEqual(readDetail(200, { data: { status: 'done', fields: { a: { value: 1 }, b: null } } }).fields, { a: 1, b: undefined });
});

test('a failed chat check says the HTTP status, the error code the stream ended with and the last of the stream', () => {
  const frame = (o) => `data: ${JSON.stringify(o)}\n\n`;
  // The error frame carries the whole partial message, so it is the end of a long stream, not all of it.
  const ended = frame({ type: 'error', message: 'The model refused.', code: 'key_budget_exhausted', kind: 'refused' });
  const stream = frame({ type: 'delta', text: 'x'.repeat(600) }) + ended;
  const ran = chatDetail(200, stream);
  assert.equal(ran.http, 200);
  assert.equal(ran.error, 'key_budget_exhausted');
  assert.ok(ran.tail.endsWith(ended) && ran.tail.length <= 400);
  // A request refused before any frame answers a JSON body whose error code is the reason.
  const refused = chatDetail(401, JSON.stringify({ success: false, error: { code: 'invalid_key' } }));
  assert.equal(refused.http, 401);
  assert.equal(refused.error, 'invalid_key');
});
