// A saved sign-in while a program runs, by failure mode: a program whose lock was taken over while it waited saves over
// the other program's pair; a running program goes on as whoever signed in to its profile since, or with a sign-in it
// cannot place because its file does not say who signed in; and a refresh token is spent although the pair it buys
// cannot be saved. The Python SDK's tests of the same rules are sdk/python/tests/test_saved_sign_in.py. A refresh token is `<session id>.<secret>`, as
// the platform makes it. No assertion prints a token: each compares first and names the field.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { mock, test } from 'node:test';

import { OpsAI, Unauthorized } from '../dist/index.js';

const BASE = 'https://ops.test';

/** The saved file with the profile `local` holding `fields`, as $OPS_CONFIG. */
function savedLogin(fields) {
  const file = join(fs.mkdtempSync(join(tmpdir(), 'ops-saved-')), 'config.json');
  const local = { baseUrl: BASE, team: 'team_a', ...fields };
  fs.writeFileSync(file, JSON.stringify({ current: 'local', profiles: { local } }));
  process.env.OPS_CONFIG = file;
  return file;
}

/** Another program's sign-in to the same profile, written over the file. */
function signedInSince(file, fields) {
  const held = JSON.parse(fs.readFileSync(file, 'utf8'));
  Object.assign(held.profiles.local, fields);
  fs.writeFileSync(file, JSON.stringify(held));
}

const answer = (status, body) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const refused = () => answer(401, { success: false, error: { code: 'unauthorized', message: 'Sign in again.' } });

/** The sign-in service: `accepted` is the access token it answers as `person`; a refresh of `renews` gives `next`.
 * `atRefresh` runs when a renewal arrives, before it is answered. */
function platform({ accepted, person, renews, next, atRefresh }) {
  const state = { refreshes: 0, served: [] };
  state.fetch = async (url, init = {}) => {
    if (new URL(url).pathname.endsWith('/v1/auth/refresh')) {
      state.refreshes += 1;
      atRefresh?.();
      if (!renews || JSON.parse(init.body).refreshToken !== renews) return refused();
      state.accepted = next[0];
      return answer(200, { success: true, data: { token: next[0], refreshToken: next[1] } });
    }
    if (init.headers?.Authorization !== `Bearer ${state.accepted ?? accepted}`) return refused();
    state.served.push(person);
    return answer(200, { success: true, data: { id: 'ag_1' } });
  };
  return state;
}

test('a program whose lock was taken over while it waited does not save over the other program\'s pair', async () => {
  const file = savedLogin({ personId: 'usr_a', accessToken: 'at-1', refreshToken: 'ses_1.rt-1' });
  try {
    const lock = `${file}.lock`;
    const service = platform({
      renews: 'ses_1.rt-1',
      next: ['at-2', 'ses_1.rt-2'],
      person: 'usr_a',
      // This program has stalled past the lock's limit (a laptop that slept): another takes the lock as left behind,
      // signs the same person in again and saves that pair, and still holds the lock when this one wakes.
      atRefresh: () => {
        fs.writeFileSync(lock, 'another program');
        signedInSince(file, { accessToken: 'at-90', refreshToken: 'ses_9.rt-90' });
      },
    });
    const ops = OpsAI.fromLogin('local', { fetch: service.fetch });
    await ops.agents.get('ag_1').catch(() => undefined);
    assert.equal(service.refreshes, 1, 'the program did not renew, so it never held the lock that was taken over');
    const saved = JSON.parse(fs.readFileSync(file, 'utf8')).profiles.local;
    assert.ok(
      saved.accessToken === 'at-90' && saved.refreshToken === 'ses_9.rt-90',
      "a program that had lost the lock saved its accessToken and refreshToken over the pair the lock's new holder wrote",
    );
    assert.ok(
      fs.existsSync(lock) && fs.readFileSync(lock, 'utf8') === 'another program',
      'a program that had lost the lock removed or replaced the lock of the program that took it over',
    );
  } finally {
    delete process.env.OPS_CONFIG;
  }
});

// What the program's file held when it started, and what the sign-in that landed in its profile afterwards wrote.
const SIGNED_IN_SINCE = [
  ['its file says who signed in', { personId: 'usr_a' }, { personId: 'usr_b' }],
  // An older opsai saved both: the tokens and no `personId`. Whose the new sign-in is cannot be told.
  ["its file is an older opsai's and does not say who", {}, {}],
];
for (const [which, mine, theirs] of SIGNED_IN_SINCE) {
  test(`a running program stops when another person signs in to its profile: ${which}`, async () => {
    const file = savedLogin({ ...mine, accessToken: 'at-1', refreshToken: 'ses_1.rt-1' });
    try {
      // The first person's access token has lapsed; the second person's answers.
      const service = platform({ accepted: 'at-7', person: 'usr_b' });
      const ops = OpsAI.fromLogin('local', { fetch: service.fetch });
      signedInSince(file, { ...theirs, accessToken: 'at-7', refreshToken: 'ses_2.rt-7' });
      const after = fs.readFileSync(file, 'utf8');
      const stopped = await ops.agents.get('ag_1').then(
        () => undefined,
        (e) => e,
      );
      assert.ok(stopped, 'a program running as one person went on as the person who signed in to its profile afterwards');
      assert.deepEqual(service.served, [], 'a call was answered as the person who signed in afterwards');
      assert.equal(service.refreshes, 0, "the program sent a refreshToken although the saved sign-in is another person's");
      assert.ok(fs.readFileSync(file, 'utf8') === after, "the program changed the saved file, which now holds another person's sign-in");
      assert.ok(
        stopped instanceof Unauthorized && stopped.code === 'sign_in_changed',
        `the program stopped with ${stopped?.name}, not Unauthorized with the code sign_in_changed`,
      );
      assert.ok(
        stopped.message.includes('local') && !stopped.message.includes('\n'),
        'the refusal is not one sentence naming the profile',
      );
    } finally {
      delete process.env.OPS_CONFIG;
    }
  });
}

test('a running program goes on when its own person signs in again', async () => {
  const file = savedLogin({ personId: 'usr_a', accessToken: 'at-1', refreshToken: 'ses_1.rt-1' });
  try {
    const service = platform({ accepted: 'at-7', person: 'usr_a' });
    const ops = OpsAI.fromLogin('local', { fetch: service.fetch });
    // The same person, a new session: its refresh token starts with another session id.
    signedInSince(file, { accessToken: 'at-7', refreshToken: 'ses_2.rt-7' });
    const got = await ops.agents.get('ag_1').catch(() => undefined);
    assert.deepEqual(got, { id: 'ag_1' }, 'the program stopped after its own person signed in again');
    assert.equal(service.refreshes, 0, "the program renewed instead of taking the pair its person's new sign-in saved");
  } finally {
    delete process.env.OPS_CONFIG;
  }
});

test('a saved file that can be neither moved over nor written is found before the refresh token is spent', async (t) => {
  const file = savedLogin({ personId: 'usr_a', accessToken: 'at-1', refreshToken: 'ses_1.rt-1' });
  try {
    const service = platform({ renews: 'ses_1.rt-1', next: ['at-2', 'ses_1.rt-2'], person: 'usr_a' });
    const ops = OpsAI.fromLogin('local', { fetch: service.fetch });
    const refusing = (code) => Object.assign(new Error(code), { code });
    // What a file mounted on its own answers to a move onto it, as a container mounts one file; and it is read-only.
    const move = mock.method(fs, 'renameSync', () => {
      throw refusing('EBUSY');
    });
    const open = fs.openSync;
    const opening = mock.method(fs, 'openSync', (path, flags, ...more) => {
      if (path === file && flags !== 'r') throw refusing('EACCES');
      return open(path, flags, ...more);
    });
    t.after(() => [move, opening].forEach((m) => m.mock.restore()));
    const stopped = await ops.agents.get('ag_1').then(
      () => undefined,
      (e) => e,
    );
    assert.equal(
      service.refreshes,
      0,
      'the refreshToken was spent before finding that its replacement cannot be saved: the sign-in is lost',
    );
    assert.ok(stopped, 'the call went on although its accessToken had lapsed');
    assert.ok(
      String(stopped.message).includes(file) && !String(stopped.message).includes('\n'),
      'the refusal is not one sentence naming the saved file',
    );
  } finally {
    delete process.env.OPS_CONFIG;
  }
});
