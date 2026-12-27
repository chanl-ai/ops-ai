// Credentials are explicit: a client made with none refuses, even in a shell whose OPS_* variables would once have
// signed it in. A client that brings its own fetch (the console's identity layer) carries its credential there.
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

import { MissingCredential, OpsAI } from '../dist/index.js';

test('a client with no credential refuses, whatever OPS_* variables hold', () => {
  process.env.OPS_API_KEY = 'ok_env';
  process.env.OPS_TOKEN = 't_env';
  process.env.OPS_BASE_URL = 'https://ops.test';
  try {
    assert.throws(() => new OpsAI({ baseUrl: 'https://ops.test' }), MissingCredential);
    assert.throws(() => new OpsAI(), MissingCredential);
    assert.throws(() => new OpsAI({ apiKey: 'ok_given' }), /baseUrl/);
    assert.doesNotThrow(() => new OpsAI({ baseUrl: 'https://ops.test', fetch: async () => new Response('{}') }));
  } finally {
    delete process.env.OPS_API_KEY;
    delete process.env.OPS_TOKEN;
    delete process.env.OPS_BASE_URL;
  }
});

// A call acts as the person whose token the client holds, so a key beside it is not sent. The Python SDK applies the same
// rule (test_client.py, test_a_person_token_in_the_saved_login_acts_as_that_person_even_beside_a_key).
test('a client holding a token and a key sends the token and not the key', async () => {
  const seen = [];
  const ops = new OpsAI({
    apiKey: 'ok_given',
    accessToken: 't_person',
    baseUrl: 'https://ops.test',
    fetch: async (input, init) => {
      seen.push(new Headers(init?.headers));
      return new Response(JSON.stringify({ success: true, data: { id: 'ag_1' } }), { headers: { 'content-type': 'application/json' } });
    },
  });
  await ops.agents.get('ag_1');
  assert.equal(seen[0].get('x-api-key'), null);
  assert.equal(seen[0].get('authorization'), 'Bearer t_person');
});

// A dev-auth stack names the person by the team header alone and refuses any token it did not sign, so a saved login
// marked anonymous sends the team and nothing else, and only to this machine.
function savedLogin(profile) {
  const dir = mkdtempSync(join(tmpdir(), 'ops-login-'));
  const file = join(dir, 'config.json');
  writeFileSync(file, JSON.stringify({ current: 'dev', profiles: { dev: { anonymous: true, team: 'team_ops', ...profile } } }));
  process.env.OPS_CONFIG = file;
}

test('an anonymous login on a local stack sends the team header and no credential', async () => {
  savedLogin({ baseUrl: 'http://127.0.0.1', services: { kb: 'http://127.0.0.1:8740' } });
  try {
    const seen = [];
    const ops = OpsAI.fromLogin(undefined, {
      fetch: async (input, init) => {
        seen.push(new Headers(init?.headers));
        return new Response(JSON.stringify({ success: true, data: [] }), { headers: { 'content-type': 'application/json' } });
      },
    });
    await ops.raw.kb.knowledge_bases_list({});
    assert.equal(seen[0].get('x-team-id'), 'team_ops');
    assert.equal(seen[0].get('authorization'), null);
    assert.equal(seen[0].get('x-api-key'), null);
  } finally {
    delete process.env.OPS_CONFIG;
  }
});

// A profile named in the file but holding no credential needs a credential added; a profile the file does not name
// needs a login. The two messages must not be swapped.
function savedProfiles(profiles) {
  const dir = mkdtempSync(join(tmpdir(), 'ops-login-'));
  const file = join(dir, 'config.json');
  writeFileSync(file, JSON.stringify({ current: 'dev', profiles }));
  process.env.OPS_CONFIG = file;
}

function refusal(make) {
  try {
    make();
  } catch (error) {
    return error;
  } finally {
    delete process.env.OPS_CONFIG;
  }
  return assert.fail('expected MissingCredential, but the client was made');
}

test('a profile the file does not hold says there is no saved login', () => {
  savedProfiles({ dev: { team: 't1' } });
  const error = refusal(() => OpsAI.fromLogin('ghost'));
  assert.ok(error instanceof MissingCredential, String(error));
  assert.match(error.message, /^No saved login/);
});

for (const [name, entry] of [
  ['a team only', { team: 't1' }],
  ['nothing', {}],
]) {
  test(`a profile holding ${name} and no credential says it holds no API key or token`, () => {
    savedProfiles({ dev: entry });
    const error = refusal(() => OpsAI.fromLogin('dev'));
    assert.ok(error instanceof MissingCredential, String(error));
    assert.match(error.message, /holds no API key or token/);
    assert.match(error.message, /anonymous/);
    assert.doesNotMatch(error.message, /No saved login/);
  });
}

for (const [name, profile] of [
  ['base address', { baseUrl: 'https://ops.example.com', services: { kb: 'http://127.0.0.1:8740' } }],
  ['service address', { baseUrl: 'http://127.0.0.1', services: { kb: 'https://kb.ops.example.com' } }],
  ['look-alike host', { baseUrl: 'http://127.0.0.1.example.com' }],
]) {
  test(`an anonymous login is refused when its ${name} is not local`, () => {
    savedLogin(profile);
    try {
      assert.throws(() => OpsAI.fromLogin(), /only a local dev stack/);
      assert.throws(() => OpsAI.fromLogin(undefined, { baseUrl: 'https://ops.example.com' }), /only a local dev stack/);
    } finally {
      delete process.env.OPS_CONFIG;
    }
  });
}
