import assert from 'node:assert/strict';
import { test } from 'node:test';

import { pushSample } from './push-request.ts';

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
