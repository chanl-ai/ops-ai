// One saved sign-in used by two programs at once, by failure mode: the second program spends a refresh token the first
// already used and both are signed out; a save that stops half way cuts the file; a lock left by a dead program blocks
// the next. The lock is the file `<saved file>.lock` beside the saved file, the one the Python SDK and `opsai` take,
// and one older than 30 seconds means its holder is gone. No assertion prints a token: each compares first and names
// the field.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { mock, test } from 'node:test';

import { OpsAI } from '../dist/index.js';

const BASE = 'https://ops.test';

/** The saved file with one signed-in profile, as $OPS_CONFIG. */
function savedLogin() {
  const file = join(fs.mkdtempSync(join(tmpdir(), 'ops-shared-')), 'config.json');
  const local = { baseUrl: BASE, team: 'team_a', accessToken: 'at-1', refreshToken: 'ses_1.rt-1' };
  fs.writeFileSync(file, JSON.stringify({ current: 'local', profiles: { local } }));
  process.env.OPS_CONFIG = file;
  return file;
}

const answer = (status, body) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

/** The sign-in service as two programs meet it: the saved access token has lapsed, a refresh token works once, and an
 * old one ends the whole sign-in. Every refresh token is `ses_1.<secret>`, one session's, as the platform makes them. */
function platform() {
  const state = { issued: 1, access: '', refresh: 'ses_1.rt-1', refreshes: 0, ended: false };
  const refused = () => answer(401, { success: false, error: { code: 'unauthorized' } });
  state.fetch = async (url, init = {}) => {
    if (new URL(url).pathname.endsWith('/v1/auth/refresh')) {
      state.refreshes += 1;
      if (state.ended || JSON.parse(init.body).refreshToken !== state.refresh) {
        state.ended = true;
        state.access = '';
        return refused();
      }
      state.issued += 1;
      state.access = `at-${state.issued}`;
      state.refresh = `ses_1.rt-${state.issued}`;
      return answer(200, { success: true, data: { token: state.access, refreshToken: state.refresh } });
    }
    if (state.access && init.headers?.Authorization === `Bearer ${state.access}`) {
      return answer(200, { success: true, data: { id: 'ag_1' } });
    }
    return refused();
  };
  return state;
}

test('a second program goes on with the pair the first renewed and spends no refresh token', async () => {
  savedLogin();
  try {
    const service = platform();
    // Two programs, each with the pair it read from the file before either renewed.
    const first = OpsAI.fromLogin('local', { fetch: service.fetch });
    const second = OpsAI.fromLogin('local', { fetch: service.fetch });
    assert.deepEqual(await first.agents.get('ag_1'), { id: 'ag_1' });
    const got = await second.agents.get('ag_1').catch(() => undefined);
    assert.ok(got, 'the second program was signed out: it spent the refreshToken the first had already used');
    assert.deepEqual(got, { id: 'ag_1' });
    assert.equal(service.refreshes, 1, 'the second program refreshed instead of reading the pair the first saved');
    assert.deepEqual(await first.agents.get('ag_1'), { id: 'ag_1' });
    assert.deepEqual(await second.agents.get('ag_1'), { id: 'ag_1' });
    assert.equal(service.ended, false);
  } finally {
    delete process.env.OPS_CONFIG;
  }
});

test('a save that stops before it finishes leaves the saved file as it was', async (t) => {
  const file = savedLogin();
  try {
    const before = fs.readFileSync(file, 'utf8');
    // The program stops between writing the new file and moving it into place.
    const move = mock.method(fs, 'renameSync', () => {
      throw new Error('the program stopped before the move');
    });
    t.after(() => move.mock.restore());
    const ops = OpsAI.fromLogin('local', { fetch: platform().fetch });
    await ops.agents.get('ag_1').catch(() => undefined);
    move.mock.restore();
    const after = fs.readFileSync(file, 'utf8');
    assert.doesNotThrow(() => JSON.parse(after), 'a save that did not finish left a saved file that is not JSON');
    assert.ok(after === before, 'a save that did not finish changed the saved file: it wrote in place, not a file moved in');
  } finally {
    delete process.env.OPS_CONFIG;
  }
});

test('a lock left longer than 30 seconds ago is taken over and removed', async () => {
  const file = savedLogin();
  try {
    const lock = `${file}.lock`;
    fs.writeFileSync(lock, '');
    const made = new Date(Date.now() - 31_000);
    fs.utimesSync(lock, made, made);
    const service = platform();
    const ops = OpsAI.fromLogin('local', { fetch: service.fetch });
    assert.deepEqual(await ops.agents.get('ag_1'), { id: 'ag_1' });
    const saved = JSON.parse(fs.readFileSync(file, 'utf8')).profiles.local;
    assert.ok(saved.accessToken === service.access && saved.refreshToken === service.refresh, 'the renewed pair was not saved');
    assert.ok(!fs.existsSync(lock), 'the renewal did not take the lock beside the saved file: the one left behind is still there');
  } finally {
    delete process.env.OPS_CONFIG;
  }
});
