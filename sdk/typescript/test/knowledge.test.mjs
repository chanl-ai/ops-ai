// The knowledge helpers and the upload they add files with, by failure mode, against a fake fetch: a pushed item
// loses the address a citation links to; the same bytes uploaded for a second purpose are refused under the first
// upload's key; a file uploaded from one SDK is not found again from the other; and a caller that names its own key
// per run is answered with a file an earlier run deleted.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { OpsAI } from '../dist/index.js';

const ok = (data) => new Response(JSON.stringify({ success: true, data }), { status: 200 });
const client = (handler) =>
  new OpsAI({ apiKey: 'ok_test', baseUrl: 'https://ops.test', team: 'team_a', fetch: async (url, init) => handler(new URL(url), init ?? {}) });

// A client whose uploads are answered, with the key each upload ticket was asked under.
const uploading = () => {
  const keys = [];
  const ops = client((url, init) => {
    if (url.pathname.endsWith('/complete')) return ok({ file: { id: 'fil_1' } });
    const header = Object.entries(init.headers ?? {}).find(([name]) => name.toLowerCase() === 'idempotency-key');
    keys.push(header?.[1]);
    return ok({ fileId: 'fil_1' });
  });
  return { ops, keys };
};
const bytes = (text) => new TextEncoder().encode(text);

test('a pushed item carries its url', async () => {
  let seen;
  const ops = client((url, init) => { seen = { url, init }; return ok({ outcome: 'created', item: { id: 'itm_1' } }); });
  const url = 'https://clinic.example/visits/missed';
  await ops.knowledge.push('src_1', 'visits/missed', { title: 'Missed visits', text: 'A missed visit is charged 20.00.', url });
  assert.equal(seen.url.pathname, '/api/kb/v1/sources/src_1/items');
  assert.deepEqual(JSON.parse(seen.init.body), { name: 'visits/missed', title: 'Missed visits', text: 'A missed visit is charged 20.00.', url });
});

test('the same bytes for another purpose are another upload', async () => {
  const { ops, keys } = uploading();
  const lease = bytes('%PDF-1.7 Unit 4 lease, sixty days notice.');
  await ops.files.upload('unit-4-lease.pdf', lease, { mime: 'application/pdf', purpose: 'knowledge_source' });
  await ops.files.upload('unit-4-lease.pdf', lease, { mime: 'application/pdf', purpose: 'knowledge_source' });
  await ops.files.upload('unit-4-lease.pdf', lease, { mime: 'application/pdf', purpose: 'case_attachment' });
  assert.equal(keys.length, 3);
  assert.ok(keys[0] && keys[0] === keys[1], `the same upload twice: ${keys[0]}, ${keys[1]}`);
  assert.notEqual(keys[2], keys[0], 'another purpose was asked under the first upload\'s key');
});

test('an upload is named by the key both SDKs give it', async () => {
  // The Python suite pins the same text for this name, these bytes, this type and this purpose.
  const { ops, keys } = uploading();
  await ops.files.upload('shift-rota.md', bytes('Night shift starts at 22:00.'), { mime: 'text/markdown', purpose: 'knowledge_source' });
  assert.deepEqual(keys, ['sdk-697f128f9e7ef80e9507b07799531730']);
});

test('an upload sends the key its caller names', async () => {
  const { ops, keys } = uploading();
  const sheet = bytes('Depot gate hours: 06:00 to 20:00.');
  await ops.files.upload('gate-hours.md', sheet, { mime: 'text/markdown', purpose: 'knowledge_source', idempotencyKey: 'depot-run-7-0' });
  assert.deepEqual(keys, ['depot-run-7-0']);
});
