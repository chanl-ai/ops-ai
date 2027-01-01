// Credentials are explicit: a client made with none refuses, even in a shell whose OPS_* variables would once have
// signed it in. A client that brings its own fetch (the console's identity layer) carries its credential there.
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { createServer as createHttpServer } from 'node:http';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { inspect } from 'node:util';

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
      for (const options of [{}, { baseUrl: 'https://ops.example.com' }]) {
        assert.throws(
          () => OpsAI.fromLogin('dev', options),
          (e) =>
            e.message ===
            'Profile dev is anonymous, which only a local dev stack accepts, and one of its addresses is not local: run `opsai login` for a deployed install.',
        );
      }
    } finally {
      delete process.env.OPS_CONFIG;
    }
  });
}

// The same addresses as LOGINS in sdk/python/tests/test_credentials.py: both clients refuse the same ones.
const LOGINS = {
  both: 'https://ana:pa55@ops.test',
  'a user only': 'https://ana55@ops.test',
  'a password only': 'https://:pa55@ops.test',
  encoded: 'https://ana%40bank:pa55%21@ops.test/base',
  'two at signs': 'https://ana:pa55@x@ops.test',
  'a blank before and a tab inside': ' ht\ttps://ana:pa55',
  'no scheme': 'ana:pa55@ops.test',
  'a port that is no number': 'https://ana:pa55@ops.test:abc',
  'a slash in the password': 'https://ana:pa55/x@ops.test',
  'no host to read': 'https://ana:pa55@[ops.test',
  'a slash missing': 'https:/ana:pa55@ops.test',
  backslashes: 'https:\\\\ana:pa55@ops.test',
  'an encoded at sign': 'https://ana:pa55%40ops.test',
  'a wide at sign': 'https://ana55\uff20ops.test',
  'cut off after the password': 'https://ana:pa55',
  brackets: 'https://ana:[pa55]@ops.test',
  'brackets round no address': 'https://[pa55]:1',
  'a bracket form only one client could read': 'http://[::1%pa55%a]:8700',
  'cut off before a bracketed host': 'https://ana:pa55[::1]:8700',
  'a bracketed host inside the port': 'https://ana:pa55.[::1]',
  'text after a bracketed host': 'http://[::1]pa55',
  'a bracket form no client can call': 'https://[v1.pa55]:1',
};
const PARTS = /ana[:%5]|pa55|ops\.test/;
/** Everything an error can show: its text, stack, cause and own properties. */
const shown = (e) => inspect(e, { depth: 9, showHidden: true });

async function refused(door) {
  try {
    await door();
  } catch (e) {
    return e;
  }
  return assert.fail('expected a refusal, but the address was taken');
}

for (const [name, address] of Object.entries(LOGINS)) {
  test(`an address that holds a login (${name}) is refused with where the key goes and never repeated`, async () => {
    const sent = [];
    const fetch = async (input) => {
      sent.push(input);
      return new Response('{"success":true,"data":{}}');
    };
    const changed = new OpsAI({ apiKey: 'k', baseUrl: 'https://ok.example', fetch });
    changed.config.services.agents = address;
    const doors = [
      () => new OpsAI({ apiKey: 'k', baseUrl: address, fetch }),
      () => new OpsAI({ apiKey: 'k', baseUrl: 'https://ok.example', services: { kb: address }, fetch }),
      () => OpsAI.anonymous(address, { fetch }),
      () => OpsAI.signIn('ana@bank.example', 'pw', { baseUrl: address, fetch }),
      () => changed.raw.agents.agents_list({}),
    ];
    for (const login of [{ anonymous: true }, { anonymous: false, apiKey: 'k' }, { anonymous: false, accessToken: 't', refreshToken: 's.r' }]) {
      for (const where of [{ baseUrl: address }, { baseUrl: 'http://127.0.0.1', services: { kb: address } }]) {
        doors.push(() => {
          savedLogin({ ...where, ...login });
          return OpsAI.fromLogin(undefined, { fetch });
        });
      }
    }
    try {
      for (const door of doors) {
        const e = await refused(door);
        assert.equal(
          e.message,
          'The address of Ops AI holds a user name or a password, or cannot be read. Correct it where it is set ' +
            '(baseUrl or services; for opsai --base-url, OPS_BASE_URL or the saved profile) and pass the key as ' +
            'apiKey (OPS_API_KEY for opsai), or sign in.',
        );
        assert.equal(e.cause, undefined);
        assert.doesNotMatch(shown(e), PARTS);
      }
    } finally {
      delete process.env.OPS_CONFIG;
    }
    assert.deepEqual(sent, [], 'a request went out');
  });
}

test('an address with no login in it is taken, by the console and the use case runner too', async () => {
  for (const address of [
    'https://ops.test', 'https://ops.test/a@b', 'https://ops.test?as=ana@bank.example', 'http://[::1]:8700', 'http://[::1]',
    'http://[fe80::1%eth0]:8700/',
    'HTTP://127.0.0.1:8700/', 'https://@ops.test', 'https://:@ops.test', 'localhost:8700', '/api/agents', '',
  ]) {
    const seen = [];
    const fetch = async (input) => {
      seen.push(input);
      return new Response('{"success":true,"data":[]}');
    };
    const ops = new OpsAI({ apiKey: 'k', baseUrl: address || 'http://localhost', services: { agents: address, kb: undefined }, fetch });
    await ops.raw.agents.agents_list({});
    assert.deepEqual(seen, [`${address.replace(/\/$/, '')}/v1/agents`]);
  }
});

test('a renewal refuses an address that holds a login and does not send the refresh token', async () => {
  const sent = [];
  const ops = new OpsAI({
    baseUrl: 'https://ok.example',
    session: { accessToken: 't', refreshToken: 's.r' },
    fetch: async (input) => {
      sent.push(input);
      ops.config.services.platform = LOGINS.both;
      return new Response('{}', { status: 401 });
    },
  });
  const e = await refused(() => ops.raw.agents.agents_list({}));
  assert.match(e.message, /^The address of Ops AI holds a user name/);
  assert.deepEqual(sent, ['https://ok.example/api/agents/v1/agents']);
});

test('an error of a call holds no part of the address and still says what failed', async () => {
  const closed = createServer().listen(0, '127.0.0.1');
  await once(closed, 'listening');
  const { port } = closed.address();
  await once(closed.close(), 'close');
  const PLACE = new RegExp(`hidden|\\.invalid|${port}|127\\.0\\.0\\.1`);
  // An address that cannot be parsed, and one that cannot be reached.
  for (const [address, code] of [['hidden.invalid', 'ERR_INVALID_URL'], [`http://127.0.0.1:${port}`, 'ECONNREFUSED']]) {
    const ops = new OpsAI({ apiKey: 'k', baseUrl: address, maxRetries: 0 });
    const streamed = async () => {
      for await (const _ of await ops.raw.agents.runs_engine_events({ path: { run_id: 'r' } }));
    };
    for (const call of [() => ops.raw.agents.agents_list({}), streamed]) {
      const e = await refused(call);
      assert.equal(e.name, 'TypeError');
      assert.equal(e.message, 'fetch failed'); // the console reads an outage from this text
      assert.equal(e.cause.code, code);
      assert.doesNotMatch(shown(e), PLACE);
    }
  }
  // The caller's own errors are passed on as they are: the same object.
  for (const own of [new DOMException('stopped', 'AbortError'), Object.assign(new Error('No access'), { status: 403 }), new TypeError('Failed to fetch')]) {
    const ops = new OpsAI({ apiKey: 'k', baseUrl: 'https://hidden.invalid', maxRetries: 0, fetch: () => Promise.reject(own) });
    assert.equal(await refused(() => ops.raw.agents.agents_list({})), own);
  }
  // So is one with a word that is also the host's name; one that holds the origin is not.
  for (const [said, kept] of [['The api refused', true], ['No answer from HTTP://API/v1', false]]) {
    const own = Object.assign(new Error(said), { status: 403 });
    const ops = new OpsAI({ apiKey: 'k', baseUrl: 'http://api', maxRetries: 0, fetch: () => Promise.reject(own) });
    assert.equal((await refused(() => ops.raw.agents.agents_list({}))) === own, kept, said);
  }
});

test('an answer cut off part way is an error that holds no part of the address', async () => {
  const cut = (req, res) => {
    const at = `http://127.0.0.1:${server.address().port}`;
    if (req.url === '/v1/files' || req.url.startsWith('/v1/files/upload')) {
      res.setHeader('content-type', 'application/json');
      return res.end(JSON.stringify({ success: true, data: { fileId: 'f1', uploadUrl: `${at}/bytes` } }));
    }
    if (req.url.startsWith('/down/')) res.statusCode = 500;
    if (req.url === '/refused/v1/agents') return res.writeHead(401).end('{}');
    res.writeHead(res.statusCode, { 'content-type': 'application/json', 'content-length': '900' });
    return res.write('{"success":', () => setTimeout(() => res.destroy(), 20));
  };
  const server = createHttpServer(cut).listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address();
  const at = `http://127.0.0.1:${port}`;
  const ops = new OpsAI({ apiKey: 'k', baseUrl: at, services: { agents: at, files: at }, maxRetries: 0 });
  const person = new OpsAI({ baseUrl: at, services: { agents: `${at}/refused`, platform: at }, session: { accessToken: 't', refreshToken: 's.r' }, maxRetries: 0 });
  const down = new OpsAI({ apiKey: 'k', baseUrl: at, services: { agents: `${at}/down` }, maxRetries: 0 });
  const stream = async (client) => {
    for await (const _ of await client.raw.agents.runs_engine_events({ path: { run_id: 'r' } }));
  };
  const calls = {
    call: () => ops.raw.agents.agents_list({}),
    stream: () => stream(ops),
    'a refused stream': () => stream(down),
    renewal: () => person.raw.agents.agents_list({}),
    upload: () => ops.files.upload('a.txt', new Uint8Array([1]), { mime: 'text/plain', purpose: 'p' }),
  };
  try {
    for (const [name, call] of Object.entries(calls)) {
      const e = await refused(call);
      assert.equal(e.message, 'fetch failed', name);
      assert.doesNotMatch(shown(e), new RegExp(`${port}|127\\.0\\.0\\.1`), name);
    }
  } finally {
    server.close();
  }
});
