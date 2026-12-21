// A URL the runner does not know must be refused: signing in there with the dev seed's password, or as staging's
// role accounts, would send those credentials to a stranger's host.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classify, usersFile } from './targets.mjs';

const staging = 'https://ops-stg.fly.dev';

test('an unknown URL is refused and names the users file to add, never treated as local or staging', () => {
  for (const url of ['https://box-7.example.dev', 'https://someone-else.fly.dev', 'http://10.0.0.5:3016']) {
    const got = classify(url, { stagingUrl: staging, hasUsersFile: () => false });
    assert.ok(got.refuse, `${url} should be refused, got ${JSON.stringify(got)}`);
    assert.match(got.refuse, new RegExp(usersFile(url).replace(/[.]/g, '\\.')));
  }
  assert.deepEqual(classify('http://localhost:3116', { stagingUrl: staging, hasUsersFile: () => false }), { kind: 'local' });
  assert.deepEqual(classify(`${staging}/`, { stagingUrl: staging, hasUsersFile: () => false }), { kind: 'staging' });
  assert.deepEqual(classify('https://box-7.example.dev', { stagingUrl: staging, hasUsersFile: () => true }),
    { kind: 'users', usersFile: usersFile('https://box-7.example.dev') });
});
