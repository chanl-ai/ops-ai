// A URL the runner does not know must be refused: signing in there with the dev seed's password, or as staging's
// role accounts, would send those credentials to a stranger's host.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { classify, targetKind, usersFile } from './targets.mjs';

const staging = 'https://ops-stg.fly.dev';

test('an unknown URL is refused and names the users file to add, never treated as local or staging', () => {
  for (const url of ['https://box-7.example.dev', 'https://someone-else.fly.dev', 'http://10.0.0.5:3016']) {
    const got = classify(url, { stagingUrl: staging, hasUsersFile: () => false });
    assert.ok(got.refuse, `${url} should be refused, got ${JSON.stringify(got)}`);
    assert.ok(got.refuse.includes(usersFile(url)), got.refuse);
  }
  assert.deepEqual(classify('http://localhost:3116', { stagingUrl: staging, hasUsersFile: () => false }), { kind: 'local' });
  assert.deepEqual(classify(`${staging}/`, { stagingUrl: staging, hasUsersFile: () => false }), { kind: 'staging' });
  assert.deepEqual(classify('https://box-7.example.dev', { stagingUrl: staging, hasUsersFile: () => true }),
    { kind: 'users', usersFile: usersFile('https://box-7.example.dev') });
});

// The same rules as packages/usecase-runner/src/deployed.ts hostRefusal, for a host with a users file.
test('a users-file host must be an https origin whose name does not say production', () => {
  const known = { stagingUrl: staging, hasUsersFile: () => true };
  for (const url of ['http://box-7.example.dev', 'https://box-7.example.dev:8443', 'https://box-7.example.dev/app',
    'https://prod-web.example.dev', 'https://ops.live.example.dev', 'https://me:pw@box-7.example.dev']) {
    assert.ok(classify(url, known).refuse, `${url} should be refused, got ${JSON.stringify(classify(url, known))}`);
  }
});

// A direct Playwright run sets UC_TARGET itself; the kind it claims must be the kind its URL is.
test('a claimed target kind is checked against its URL, so staging accounts never go to another host', () => {
  const known = { stagingUrl: staging, hasUsersFile: () => false };
  assert.throws(() => targetKind('https://evil.example', 'staging', known), /not a known target|not the/);
  assert.throws(() => targetKind('https://ops-stg.fly.dev.evil.example', 'staging', known));
  assert.throws(() => targetKind(staging, 'local', known));
  assert.equal(targetKind(staging, 'staging', known).kind, 'staging');
  assert.equal(targetKind('http://localhost:3116', '', known).kind, 'local');
});
