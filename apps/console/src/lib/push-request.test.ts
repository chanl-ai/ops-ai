import assert from 'node:assert/strict';
import { test } from 'node:test';

import { knowledgeAddress, pushSample } from './push-request.ts';

test('the sample request posts one item to the source’s own address, with a key and the team named', () => {
  const s = pushSample('https://kb.example.com/v1/', 'src_42');
  assert.equal(s.address, 'https://kb.example.com/v1/sources/src_42/items');
  assert.match(s.curl, /^curl -X POST https:\/\/kb\.example\.com\/v1\/sources\/src_42\/items \\\n/);
  assert.match(s.curl, /-H "Authorization: Bearer \$OPS_API_KEY"/);
  assert.match(s.curl, /-H "X-Team-Id: \$OPS_TEAM"/);
  const body = JSON.parse(/-d '(.*)'$/s.exec(s.curl)![1]);
  assert.deepEqual(Object.keys(body), ['name', 'title', 'text']);
});

test('no key and no secret is ever written into the sample', () => {
  assert.doesNotMatch(pushSample('https://kb.example.com/v1', 'src_42').curl, /sk_|Bearer [A-Za-z0-9]{8,}/);
});

test('the address shown is the one the service answers on: a knowledge service of its own is given its /v1', () => {
  assert.equal(knowledgeAddress('http://kb.internal:8105', 'https://ops.example.com/v1'), 'http://kb.internal:8105/v1');
  assert.equal(knowledgeAddress('http://kb.internal:8105/', undefined), 'http://kb.internal:8105/v1');
  assert.equal(pushSample(knowledgeAddress('http://kb.internal:8105', undefined), 'src_42').address, 'http://kb.internal:8105/v1/sources/src_42/items');
});

test('with one address for every area the address already ends in /v1 and is shown as it is', () => {
  assert.equal(knowledgeAddress(undefined, 'https://ops.example.com/v1/'), 'https://ops.example.com/v1');
  assert.equal(knowledgeAddress(undefined, undefined), 'https://ops.example.com/v1');
});
