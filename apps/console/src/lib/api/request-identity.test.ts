// The token a console call leaves with, through the real platform provider and the real request layer; only the network
// is faked. Each test names one way a signed-in call meets a token the service no longer accepts.
import assert from 'node:assert/strict';
import { mock, test } from 'node:test';

import { createPlatformProvider } from '../auth/providers/platform.ts';
import { fetchWithIdentity, setIdentitySource } from './request-identity.ts';

const principal = { kind: 'person', sub: 'usr_admin', email: 'a.rivera@harborpine.example', name: 'Ana Rivera', tenantId: 'local', teamId: 'team_wealth', teamIds: ['team_wealth'], scopes: [], authMethod: 'dev' };
const issue = (token: string, refreshToken: string, secondsLeft: number) => ({ token, refreshToken, expiresAt: new Date(Date.now() + secondsLeft * 1000).toISOString(), principal });

/**
 * platform-service and one other service, faked. `refused` is the tokens the service answers 401 for (with `code`);
 * `refreshDown` makes the refresh route unreachable. `seen` is every token the service received, in order.
 */
async function signedIn(first: { secondsLeft: number }, opts: { refused: string[]; code?: string; refreshDown?: boolean }) {
  const data = new Map<string, string>();
  const storage = { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k) };
  (globalThis as { window?: unknown }).window = { localStorage: storage, addEventListener: () => undefined };
  // The refresh timer is what normally renews a token ahead of expiry. A background tab, a sleeping laptop or a busy
  // page runs it late, so these tests run it never: whatever keeps a call off an expired token has to be in the call.
  mock.method(globalThis, 'setTimeout', (() => 0) as unknown as typeof setTimeout);
  const seen: string[] = [];
  const refreshes: string[] = [];
  let attempts = 0;
  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    const path = String(url);
    if (path.endsWith('/v1/auth/sign-in')) return Response.json({ success: true, data: issue('T1', 'ses.1', first.secondsLeft) });
    if (path.endsWith('/v1/auth/refresh')) {
      attempts++;
      if (opts.refreshDown) throw new TypeError('fetch failed');
      refreshes.push(JSON.parse(String(init?.body)).refreshToken);
      return Response.json({ success: true, data: issue(`T${refreshes.length + 1}`, `ses.${refreshes.length + 1}`, 900) });
    }
    const token = String((init?.headers as Record<string, string>).Authorization).replace('Bearer ', '');
    seen.push(token);
    if (opts.refused.includes(token)) return Response.json({ success: false, error: { code: opts.code ?? 'unauthenticated', message: 'Sign in again.' } }, { status: 401 });
    return Response.json({ success: true, data: {} });
  }) as typeof fetch;
  const provider = createPlatformProvider('http://platform');
  setIdentitySource({ current: provider.identity, renew: provider.renew, ready: provider.ready });
  await provider.signInWithPassword('a.rivera@harborpine.example', 'northfield-demo');
  return {
    seen,
    refreshes,
    attempts: () => attempts,
    call: () => fetchWithIdentity('http://service/v1/knowledge-bases/options'),
    done: () => {
      mock.restoreAll();
      delete (globalThis as { window?: unknown }).window;
    },
  };
}

test('a call made after the token ran out waits for the renewal and never sends the lapsed token', async () => {
  const world = await signedIn({ secondsLeft: -2 }, { refused: ['T1'] });
  try {
    const res = await world.call();
    assert.equal(res.status, 200);
    assert.deepEqual(world.seen, ['T2'], 'the service saw only the new token, so the browser logged no 401');
    assert.equal(world.refreshes.length, 1);
  } finally {
    world.done();
  }
});

test('calls made together on a lapsed token share one renewal and all go out with its token', async () => {
  const world = await signedIn({ secondsLeft: -2 }, { refused: ['T1'] });
  try {
    const answers = await Promise.all([world.call(), world.call(), world.call()]);
    assert.deepEqual(answers.map((r) => r.status), [200, 200, 200]);
    assert.deepEqual(world.seen, ['T2', 'T2', 'T2']);
    assert.equal(world.refreshes.length, 1, 'the refresh token works once, so a second renewal would end the session');
  } finally {
    world.done();
  }
});

test('a 401 permissions_changed renews once for every call in flight and retries each call once', async () => {
  const world = await signedIn({ secondsLeft: 600 }, { refused: ['T1'], code: 'permissions_changed' });
  try {
    const answers = await Promise.all([world.call(), world.call(), world.call()]);
    assert.deepEqual(answers.map((r) => r.status), [200, 200, 200]);
    assert.deepEqual(world.seen, ['T1', 'T1', 'T1', 'T2', 'T2', 'T2']);
    assert.equal(world.refreshes.length, 1);
  } finally {
    world.done();
  }
  const refusing = await signedIn({ secondsLeft: 600 }, { refused: ['T1', 'T2'], code: 'permissions_changed' });
  try {
    assert.equal((await refusing.call()).status, 401, 'a call the service still refuses after the renewal comes back as that 401');
    assert.deepEqual(refusing.seen, ['T1', 'T2'], 'one retry, not a loop');
  } finally {
    refusing.done();
  }
});

test('while platform-service is unreachable a call is not held up by a renewal on every call', async () => {
  const world = await signedIn({ secondsLeft: 10 }, { refused: [], refreshDown: true });
  try {
    for (let i = 0; i < 3; i++) assert.equal((await world.call()).status, 200);
    assert.deepEqual(world.seen, ['T1', 'T1', 'T1'], 'the token still has life, so each call goes out with it');
    assert.equal(world.attempts(), 1, 'one try, then the call goes on with the token it has until the retry window passes');
  } finally {
    world.done();
  }
});
