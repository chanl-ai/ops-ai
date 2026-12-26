// The addresses a use case script asks the runner for, by failure mode: a mail port that ignores the offset or the
// shared containers, a database URL that names this machine inside the devcontainer, and a stack address that stays on
// the default port when the stack runs on an offset. The rules are make/env.mk's; each case sets only what it names.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { pgUrl, sidePort, stackUrl } from './addresses.ts';

const SIDE_PORTS = [
  ['greenmail-smtp', 'OPS_GREENMAIL_SMTP_PORT', 3025],
  ['greenmail-imap', 'OPS_GREENMAIL_IMAP_PORT', 3143],
  ['mailpit-smtp', 'OPS_MAILPIT_SMTP_PORT', 1025],
  ['mailpit-http', 'OPS_MAILPIT_HTTP_PORT', 8025],
] as const;

const STACK = [
  ['platform', 'OPS_PLATFORM_PORT', 8710],
  ['agents', 'OPS_AGENTS_PORT', 8700],
  ['tools', 'OPS_TOOLS_PORT', 8720],
  ['kb', 'OPS_KB_PORT', 8740],
  ['files', 'OPS_FILES_PORT', 8750],
  ['documents', 'OPS_DOCUMENTS_PORT', 8760],
  ['models', 'OPS_MODELS_PORT', 8730],
] as const;

const READ = [
  'OPS_PORT_OFFSET', 'OPS_INFRA', 'OPS_DATABASE_URL', 'OPS_PG_PORT', 'OPS_USECASE_DB', 'OPS_CONSOLE_PORT', 'OPS_CONVERTER_PORT',
  ...SIDE_PORTS.map(([, name]) => name),
  ...STACK.map(([, name]) => name),
];

// Runs `body` with only `vars` set among the variables the helpers read, then puts the caller's values back.
function withEnv<T>(vars: Record<string, string>, body: () => T): T {
  const kept = new Map(READ.map((name) => [name, process.env[name]]));
  for (const name of READ) delete process.env[name];
  Object.assign(process.env, vars);
  try {
    return body();
  } finally {
    for (const [name, value] of kept) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  }
}

test('sidePort moves by a tenth of the offset, stays at the base on shared infra, and takes the variable first', () => {
  for (const [name, variable, base] of SIDE_PORTS) {
    assert.equal(withEnv({}, () => sidePort(name)), base, `${name} with nothing set`);
    assert.equal(withEnv({ OPS_PORT_OFFSET: '100' }, () => sidePort(name)), base + 10, `${name} at offset 100`);
    assert.equal(withEnv({ OPS_PORT_OFFSET: '100', OPS_INFRA: 'shared' }, () => sidePort(name)), base, `${name} on shared infra`);
    assert.equal(withEnv({ OPS_PORT_OFFSET: '100', [variable]: String(base + 7) }, () => sidePort(name)), base + 7, `${name} with ${variable}`);
  }
});

test('sidePort refuses a name it does not know', () => {
  assert.throws(() => withEnv({}, () => sidePort('mailpit')), /mailpit/);
});

test('pgUrl on external infra names the host of OPS_DATABASE_URL, or the side container without one', () => {
  const external = { OPS_INFRA: 'external', OPS_PG_PORT: '6477' };
  assert.equal(withEnv(external, () => pgUrl('ops_one')), 'postgresql://ops:ops@postgres:5432/ops_one');
  assert.equal(
    withEnv({ ...external, OPS_DATABASE_URL: 'postgresql+asyncpg://ops:ops@localhost:5432/ops_runtime' }, () => pgUrl('ops_one')),
    'postgresql://ops:ops@localhost:5432/ops_one',
  );
});

test('pgUrl on this machine uses OPS_PG_PORT and, with no database named, the run\'s own', () => {
  assert.equal(withEnv({}, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:5477/ops_one');
  assert.equal(withEnv({ OPS_PG_PORT: '5577' }, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:5577/ops_one');
  assert.equal(withEnv({}, () => pgUrl()), 'postgresql://ops:ops@localhost:5477/ops_usecase');
  assert.equal(withEnv({ OPS_USECASE_DB: 'ops_usecase_7' }, () => pgUrl()), 'postgresql://ops:ops@localhost:5477/ops_usecase_7');
});

test('pgUrl counts an empty OPS_PG_PORT as not set: the default port plus the offset', () => {
  assert.equal(withEnv({ OPS_PG_PORT: '', OPS_PORT_OFFSET: '100' }, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:5577/ops_one');
});

test('stackUrl takes a named converter port over the offset', () => {
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100', OPS_CONVERTER_PORT: '9780' }, () => stackUrl('converter')), 'http://127.0.0.1:9780');
});

test('stackUrl adds the offset to each service\'s port, takes the variable first, and puts the console on localhost', () => {
  for (const [service, variable, port] of STACK) {
    assert.equal(withEnv({}, () => stackUrl(service)), `http://127.0.0.1:${port}`, `${service} with nothing set`);
    assert.equal(withEnv({ OPS_PORT_OFFSET: '100' }, () => stackUrl(service)), `http://127.0.0.1:${port + 100}`, `${service} at offset 100`);
    assert.equal(withEnv({ OPS_PORT_OFFSET: '100', [variable]: '9999' }, () => stackUrl(service)), 'http://127.0.0.1:9999', `${service} with ${variable}`);
  }
  assert.equal(withEnv({}, () => stackUrl('console')), 'http://localhost:3016');
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100' }, () => stackUrl('console')), 'http://localhost:3116');
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100', OPS_CONSOLE_PORT: '4016' }, () => stackUrl('console')), 'http://localhost:4016');
});

test('pgUrl on this machine adds the offset to the database port unless the infrastructure is shared', () => {
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100' }, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:5577/ops_one');
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100', OPS_INFRA: 'shared' }, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:5477/ops_one');
  assert.equal(withEnv({ OPS_PORT_OFFSET: '100', OPS_PG_PORT: '6477' }, () => pgUrl('ops_one')), 'postgresql://ops:ops@localhost:6477/ops_one');
});
