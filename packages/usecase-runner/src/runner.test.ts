// One test per way the runner could report a use case wrongly.
import assert from 'node:assert/strict';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { mock, test } from 'node:test';
import { main, test as runUseCases } from './cli.ts';
import { coverage } from './coverage.ts';
import { portBusy, serve, stackEnv } from './harness.ts';
import { BASE_URL_VAR, DB_VAR, isolate, pgUrl, PORT_VARS } from './isolation.ts';
import type { Layer } from './layers.ts';
import { parseRegistry, RegistryError } from './registry.ts';
import { EXIT, exitFor, parseChecks, verdict } from './report.ts';
import { resolveScript } from './resolve.ts';
import { childEnv, pluginsRepoRefusal } from './run.ts';
import { nextId, scaffold } from './scaffold.ts';
import { loadGreen, loadRun, StoryError, type SavedRun } from './stories.ts';

const TABLE = `# Use cases

| Id | Service | Title | Layers | Status |
|---|---|---|---|---|
| uc-001 | agents-service | Chat turn with citation | api | passing |
| uc-002 | agents-service | Approval with step-up | api, ui | passing |
`;

function repo(): string {
  const root = mkdtempSync(join(tmpdir(), 'ucr-'));
  mkdirSync(join(root, 'docs/usecases/agents-service/scripts'), { recursive: true });
  mkdirSync(join(root, 'services/agents-service'), { recursive: true });
  mkdirSync(join(root, 'apps/console'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/README.md'), TABLE);
  writeFileSync(join(root, 'docs/README.md'), '| `usecases/README.md` | Registry |\n');
  return root;
}

test('registry rows parse with their layers', () => {
  const r = parseRegistry(TABLE);
  assert.deepEqual(r.map((u) => [u.id, u.layers]), [['uc-001', ['api']], ['uc-002', ['api', 'ui']]]);
});

test('an area id parses and does not move the next numbered id', () => {
  const r = parseRegistry(TABLE.replace('uc-002', 'uc-platform-1'));
  assert.deepEqual(r.map((u) => u.id), ['uc-001', 'uc-platform-1']);
  assert.equal(nextId(r), 'uc-002');
});

test('a row with an unknown layer is refused, not silently dropped', () => {
  assert.throws(() => parseRegistry(TABLE.replace('api, ui', 'api, e2e')), RegistryError);
});

test('a duplicated id is refused', () => {
  assert.throws(() => parseRegistry(TABLE.replace('uc-002', 'uc-001')), /listed twice/);
});

test('a script that printed no check fails even with exit 0', () => {
  assert.deepEqual(verdict(0, parseChecks('started\nstopped\n')), { pass: false, reason: 'script printed no PASS line, so nothing was checked' });
});

test('a FAIL line fails the use case even when the script exits 0', () => {
  assert.equal(verdict(0, parseChecks('PASS a\nFAIL b: wrong\n')).pass, false);
});

test('a non-zero exit fails the use case even when every printed check passed', () => {
  assert.equal(verdict(1, parseChecks('PASS a\n')).pass, false);
});

test('all checks passing with exit 0 is a pass', () => {
  assert.equal(verdict(0, parseChecks('PASS a\nPASS b\n')).pass, true);
});

test('a layer whose provider does not exist is unavailable and says what to run', () => {
  const root = repo();
  const uc = parseRegistry(TABLE)[0]!;
  const r = resolveScript(root, uc, 'sdk');
  assert.equal(r.kind, 'unavailable');
  assert.match(r.kind === 'unavailable' ? r.reason : '', /run LAYER=api/);
});

test('a required layer with no script is missing, and a written one resolves', () => {
  const root = repo();
  const uc = parseRegistry(TABLE)[0]!;
  assert.equal(resolveScript(root, uc, 'api').kind, 'missing');
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-001-api.py'), '');
  assert.deepEqual(resolveScript(root, uc, 'api'), {
    kind: 'script',
    path: 'docs/usecases/agents-service/scripts/test-uc-001-api.py',
    runtime: 'python',
  });
});

test('only-unavailable outcomes exit 3, so "nothing ran" is never reported as a pass', () => {
  assert.equal(exitFor([{ id: 'uc-001', layer: 'sdk', status: 'UNAVAILABLE', detail: '' }]), EXIT.unavailable);
  assert.equal(exitFor([{ id: 'uc-001', layer: 'api', status: 'PASS', detail: '' }, { id: 'uc-002', layer: 'api', status: 'FAIL', detail: '' }]), EXIT.failed);
});

test('model keys are removed unless APPROVED_REAL_CALLS is a positive count', () => {
  const keys = { OPENAI_API_KEY: 'k', ANTHROPIC_API_KEY: 'k' };
  for (const approved of [undefined, '', '0', 'yes']) {
    const { env, realCalls } = childEnv({ ...keys, APPROVED_REAL_CALLS: approved }, '/r');
    assert.equal(env.OPENAI_API_KEY, undefined, `kept with APPROVED_REAL_CALLS=${approved}`);
    assert.equal(realCalls, 0);
  }
  const { env, realCalls } = childEnv({ ...keys, APPROVED_REAL_CALLS: '5' }, '/r');
  assert.equal(env.OPENAI_API_KEY, 'k');
  assert.equal(realCalls, 5);
});

test('coverage marks a missing required script apart from a layer that does not exist yet', () => {
  const root = repo();
  const [row] = coverage(root, parseRegistry(TABLE), 'agents-service').filter((r) => r.id === 'uc-002');
  assert.deepEqual(row!.cells, { api: 'missing', sdk: 'not available yet', cli: 'not available yet', ui: 'missing', mcp: 'not available yet' });
});

test('new takes the next id, registers it, and its stub script fails until written', () => {
  const root = repo();
  const made = scaffold(root, parseRegistry(TABLE), 'agents-service', 'Thread list by graph');
  assert.equal(made.id, 'uc-003');
  assert.match(readFileSync(join(root, 'docs/usecases/README.md'), 'utf8'), /\| uc-003 \| agents-service \| Thread list by graph \| api \| draft \|/);
  assert.match(readFileSync(join(root, 'docs/README.md'), 'utf8'), /usecases\/agents-service\/thread-list-by-graph\.md/);
  const stub = readFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-003-api.py'), 'utf8');
  assert.match(stub, /check\("1 script written", False/);
});

test('a new use case skips an id a job-folder page or another branch already uses', () => {
  const root = repo();
  const git = (...a: string[]) => execFileSync('git', ['-C', root, ...a], { stdio: 'pipe' });
  git('init', '-q');
  git('add', '-A');
  git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'base');
  writeFileSync(join(root, 'docs/usecases/README.md'), `${TABLE}| uc-004 | agents-service | Open elsewhere | api | draft |\n`);
  git('add', '-A');
  git('-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '-m', 'other branch');
  git('update-ref', 'refs/remotes/origin/other', 'HEAD');
  git('reset', '-q', '--hard', 'HEAD~1');
  // Only in this working tree: no remote ref holds uc-003, so the tree walk alone has to see it.
  mkdirSync(join(root, 'docs/usecases/workflows/an-agent-step-holds-a-write'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/workflows/an-agent-step-holds-a-write/index.md'), '# uc-003: An agent step holds a write\n');
  assert.equal(scaffold(root, parseRegistry(TABLE), 'agents-service', 'Thread list by graph').id, 'uc-005');
});

test('new skips an id whose script exists without a registry row, and leaves that script as it was', () => {
  const root = repo();
  const held = join(root, 'docs/usecases/agents-service/scripts/test-uc-003-ui.mjs');
  mkdirSync(dirname(held), { recursive: true });
  writeFileSync(held, 'written');
  const made = scaffold(root, parseRegistry(TABLE), 'agents-service', 'Thread list by graph');
  assert.equal(made.id, 'uc-004');
  assert.equal(readFileSync(held, 'utf8'), 'written');
});

test('the ui harness starts the services of the tree the runner was invoked from', () => {
  const other = repo();
  assert.equal(childEnv({}, other).env.OPS_USECASE_ROOT, other);
  // Imported the way a ui script imports it, with the runner's environment: ROOT must be that tree, not this package's.
  const harness = new URL('./harness.ts', import.meta.url).href;
  const printed = execFileSync(process.execPath, ['--input-type=module', '-e', `const m = await import(${JSON.stringify(harness)}); console.log(m.ROOT)`], {
    env: { ...process.env, OPS_USECASE_ROOT: other },
    encoding: 'utf8',
  });
  assert.equal(printed.trim(), other);
});

test('a service that never gets healthy is stopped when the harness gives up, so its port is free for the next run', async () => {
  const port = await new Promise<number>((done) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const p = (s.address() as { port: number }).port;
      s.close(() => done(p));
    });
  });
  const stuck = `require('node:http').createServer((q, r) => { r.statusCode = 503; r.end(); }).listen(${port}, '127.0.0.1')`;
  await assert.rejects(serve('stuck', port, [process.execPath, '-e', stuck], tmpdir(), process.env, `http://127.0.0.1:${port}/`, 2_000), /not ready/);
  await new Promise((r) => setTimeout(r, 500));
  assert.equal(await portBusy(port), false);
});

test('a run whose embed app never answered still removes its embed build folder and tsconfig', () => {
  const tree = repo();
  const cache = join(tree, 'apps/embed/node_modules/.cache');
  const [build, tsconfig] = [join(cache, 'next-usecase-20999'), join(cache, 'tsconfig-usecase-20999.json')];
  mkdirSync(build, { recursive: true });
  for (const file of [join(build, 'trace'), tsconfig, join(tree, 'apps/embed/tsconfig.json')]) writeFileSync(file, '{}');
  const harness = new URL('./harness.ts', import.meta.url).href;
  // No server: `serve` threw before it could hand one back.
  execFileSync(process.execPath, ['--input-type=module', '-e', `const m = await import(${JSON.stringify(harness)}); await m.clearEmbed(undefined, '{}')`], {
    env: { ...process.env, OPS_USECASE_ROOT: tree, OPS_USECASE_EMBED_PORT: '20999' },
  });
  assert.deepEqual([existsSync(build), existsSync(tsconfig)], [false, false]);
});

test('a run stopped by SIGTERM leaves no process of its stack, even a wrapper that ignores SIGTERM', async () => {
  const port = await new Promise<number>((done) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const p = (s.address() as { port: number }).port;
      s.close(() => done(p));
    });
  });
  const marker = `UCR_TEARDOWN_${process.pid}_${port}`;
  // A service shaped like pnpm: it ignores SIGTERM and its server child keeps running under it. The marker is in each
  // process's arguments, which ps shows; macOS does not show another process's environment.
  const service = [
    `// ${marker}`,
    "process.on('SIGTERM', () => {});",
    `require('node:child_process').spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000) // ${marker}'], { stdio: 'ignore' });`,
    `require('node:http').createServer((q, r) => r.end('ok')).listen(${port}, '127.0.0.1');`,
  ].join('\n');
  const run = [
    `import { serve } from ${JSON.stringify(new URL('./harness.ts', import.meta.url).href)};`,
    `await serve('teardown', ${port}, [process.execPath, '-e', ${JSON.stringify(service)}], process.cwd(), process.env, 'http://127.0.0.1:${port}/', 10_000);`,
    "console.log('ready');",
    'setInterval(() => {}, 1000);',
  ].join('\n');
  const left = () => execFileSync('ps', ['-axww', '-o', 'pid=,command='], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }).split('\n').filter((l) => l.includes(marker));
  const child = spawn(process.execPath, ['--input-type=module', '-e', run], { cwd: tmpdir(), stdio: ['ignore', 'pipe', 'inherit'] });
  try {
    await new Promise<void>((done, fail) => {
      child.stdout!.on('data', (d: Buffer) => d.toString().includes('ready') && done());
      child.once('exit', (code) => fail(new Error(`the run exited with ${code} before its service was ready`)));
    });
    assert.ok(left().length >= 3, 'the run, its service and the service child are running');
    child.kill('SIGTERM');
    await new Promise((r) => child.once('exit', r));
    let still = left();
    for (let i = 0; i < 20 && still.length; i++) await new Promise((r) => setTimeout(r, 250)), (still = left());
    assert.deepEqual(still, []);
  } finally {
    child.kill('SIGKILL');
    for (const line of left()) process.kill(Number(line.trim().split(' ')[0]), 'SIGKILL');
  }
});

test('a Python use case stopped by SIGTERM leaves no process of its services, even one that ignores SIGTERM', async () => {
  const port = await new Promise<number>((done) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const p = (s.address() as { port: number }).port;
      s.close(() => done(p));
    });
  });
  const marker = `UCR_PY_TEARDOWN_${process.pid}_${port}`;
  const dir = mkdtempSync(join(tmpdir(), 'ucr-py-'));
  // The service ignores SIGTERM and starts a child of its own, as a wrapper does; the marker is in every argv.
  writeFileSync(
    join(dir, 'service.py'),
    [
      `# ${marker}`,
      'import http.server, signal, subprocess, sys',
      'signal.signal(signal.SIGTERM, signal.SIG_IGN)',
      `subprocess.Popen([sys.executable, "-c", "import time  # ${marker}\\nwhile True: time.sleep(1)"])`,
      'class H(http.server.BaseHTTPRequestHandler):',
      '    def do_GET(self):',
      '        self.send_response(200)',
      '        self.end_headers()',
      '    def log_message(self, *a):',
      '        pass',
      `http.server.HTTPServer(("127.0.0.1", ${port}), H).serve_forever()`,
    ].join('\n'),
  );
  writeFileSync(
    join(dir, 'run.py'),
    [
      'import os, sys, time',
      'from usecase_harness import _serve',
      `with _serve("teardown", [sys.executable, ${JSON.stringify(join(dir, 'service.py'))}], ${port}, dict(os.environ)):`,
      '    print("ready", flush=True)',
      '    while True:',
      '        time.sleep(1)',
    ].join('\n'),
  );
  const root = new URL('../../../', import.meta.url).pathname;
  const left = () => execFileSync('ps', ['-axww', '-o', 'pid=,command='], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }).split('\n').filter((l) => l.includes(marker) || l.includes(join(dir, 'service.py')));
  const child = spawn('uv', ['run', '--quiet', '--directory', join(root, 'services/agents-service'), 'python', join(dir, 'run.py')], {
    env: { ...process.env, PYTHONPATH: join(root, 'docs/usecases/lib') },
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  try {
    await new Promise<void>((done, fail) => {
      child.stdout!.on('data', (d: Buffer) => d.toString().includes('ready') && done());
      child.once('exit', (code) => fail(new Error(`the script exited with ${code} before its service was ready`)));
    });
    assert.ok(left().length >= 2, 'the service and its child are running');
    child.kill('SIGTERM');
    await new Promise((r) => child.once('exit', r));
    let still = left();
    for (let i = 0; i < 60 && still.length; i++) await new Promise((r) => setTimeout(r, 250)), (still = left());
    assert.deepEqual(still, []);
  } finally {
    child.kill('SIGKILL');
    for (const line of left()) process.kill(Number(line.trim().split(' ')[0]), 'SIGKILL');
  }
});

test('a Python service whose group holds only an exited process stops cleanly, as macOS refuses signals to it', () => {
  // macOS answers EPERM, not ESRCH, to a signal for a group whose only members have exited and wait to be reaped.
  const root = new URL('../../../', import.meta.url).pathname;
  const script = [
    'import subprocess, sys, time',
    'from usecase_harness import _stop',
    'proc = subprocess.Popen(["true"], start_new_session=True)',
    'time.sleep(0.5)',
    '_stop(proc, grace=2)',
    'print("stopped", proc.returncode)',
  ].join('\n');
  const out = execFileSync('uv', ['run', '--quiet', '--directory', join(root, 'services/agents-service'), 'python', '-c', script], {
    env: { ...process.env, PYTHONPATH: join(root, 'docs/usecases/lib') },
    encoding: 'utf8',
  });
  assert.match(out, /stopped 0/);
});

test('a use case sets the agents service env, and model keys never reach it', () => {
  const env = stackEnv({ OPENAI_API_KEY: 'k', PATH: '/bin' }, { OPS_REGISTRY_AUTO_APPROVE: 'false', ANTHROPIC_API_KEY: 'x' });
  assert.equal(env.OPS_REGISTRY_AUTO_APPROVE, 'false');
  assert.equal(env.PATH, '/bin');
  assert.equal(env.OPENAI_API_KEY, undefined);
  assert.equal(env.ANTHROPIC_API_KEY, undefined);
});

test("the shared stack's models-service route does not reach a use case unless the use case passes it", () => {
  const shared = { OPS_MODELS_URL: 'http://127.0.0.1:8730', OPS_MODELS_KEY: 'dev', OPS_MODELS_FAKE_OPENAI_URL: 'http://127.0.0.1:8746' };
  const env = stackEnv(shared);
  assert.deepEqual([env.OPS_MODELS_URL, env.OPS_MODELS_KEY, env.OPS_MODELS_FAKE_OPENAI_URL], [undefined, undefined, undefined]);
  assert.equal(stackEnv(shared, { OPS_MODELS_URL: 'http://127.0.0.1:9000' }).OPS_MODELS_URL, 'http://127.0.0.1:9000');
});

test("the shared stack's platform-service does not reach a use case that runs without one", () => {
  // A run without platform-service still has the shared stack's exported OPS_PLATFORM_URL; with it, each service
  // builds a policy reader that gets 404s and fails closed (uc-019's dev auto-approve opened a review).
  assert.equal(stackEnv({ OPS_PLATFORM_URL: 'http://127.0.0.1:8710' }).OPS_PLATFORM_URL, undefined);
  assert.equal(stackEnv({}, { OPS_PLATFORM_URL: 'http://127.0.0.1:9710' }).OPS_PLATFORM_URL, 'http://127.0.0.1:9710');
});

// Stands in for a harness script: holds the agents port and claims the database (a directory per name) the way the
// harness defaults them, and fails when another run already holds either.
const CLAIMS = `
import { mkdirSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
const port = Number(process.env.OPS_USECASE_AGENTS_PORT ?? 8790);
const db = process.env.OPS_USECASE_DB ?? 'ops_usecase';
const claim = new URL('../../../db-' + db, import.meta.url);
try { mkdirSync(claim); } catch { console.log('FAIL database ' + db + ' is in use by another run'); process.exit(1); }
const s = createServer().once('error', () => { console.log('FAIL port ' + port + ' is in use'); process.exit(1); });
s.listen(port, '127.0.0.1', () => setTimeout(() => { s.close(); rmSync(claim, { recursive: true }); console.log('PASS ran alone'); }, 1500));
`;

test('two runs at once each get their own database and ports, and each drops only its own database', async () => {
  const root = repo();
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-001-api.mjs'), CLAIMS);
  const parent = { ...process.env };
  for (const k of [...PORT_VARS, DB_VAR]) delete parent[k];
  const dropped: string[] = [];
  const drop = async (_root: string, _env: NodeJS.ProcessEnv, name: string) => (dropped.push(name), true);
  const registry = parseRegistry(TABLE);
  const codes = await Promise.all([1, 2].map(() => runUseCases(root, registry, 'uc-001', 'api', { parent, drop })));
  assert.deepEqual(codes, [EXIT.ok, EXIT.ok]);
  assert.equal(new Set(dropped).size, 2);
  for (const name of dropped) assert.match(name, /^ops_usecase_r\d+_[0-9a-f]{6}$/);
});

// Stands in for a harness script that reads what an earlier script left: it notes its database, and fails when that
// database is one a script before it used.
const USED = `
import { appendFileSync, existsSync, readFileSync } from 'node:fs';
const log = new URL('../../../databases-used', import.meta.url);
const db = process.env.OPS_USECASE_DB;
const seen = existsSync(log) ? readFileSync(log, 'utf8').split('\\n') : [];
appendFileSync(log, db + '\\n');
console.log(seen.includes(db) ? 'FAIL ' + db + ' holds an earlier use case\\'s rows' : 'PASS ' + db + ' is new');
`;

test('each use case in a run gets its own database, dropped before the next one starts', async () => {
  const root = repo();
  for (const id of ['uc-001', 'uc-002']) writeFileSync(join(root, `docs/usecases/agents-service/scripts/test-${id}-api.mjs`), USED);
  const parent = { ...process.env };
  for (const k of [...PORT_VARS, DB_VAR]) delete parent[k];
  const used = () => readFileSync(join(root, 'docs/databases-used'), 'utf8').trim().split('\n');
  const dropped: { name: string; scriptsRun: number }[] = [];
  const drop = async (_root: string, _env: NodeJS.ProcessEnv, name: string) => (dropped.push({ name, scriptsRun: used().length }), true);
  assert.equal(await runUseCases(root, parseRegistry(TABLE), undefined, 'api', { parent, drop }), EXIT.ok);
  const names = used();
  assert.equal(new Set(names).size, 2, names.join());
  assert.deepEqual(dropped, [{ name: names[0], scriptsRun: 1 }, { name: names[1], scriptsRun: 2 }]);
});

test('a Stories table that is proved by a step it does not have is refused before any script runs', async () => {
  const root = repo();
  writeFileSync(
    join(root, 'docs/usecases/agents-service/chat.md'),
    '# Chat\n\nStatus: current. Id: `uc-001`. Service: `agents-service`. Layers: api.\n\n## Stories\n\n| # | Story | Layer | Steps | Proved by |\n|---|---|---|---|---|\n| S1 | A person chats | api | 1-2 | 9-22 |\n\n## Steps and expected results\n',
  );
  const ran = join(root, 'ran');
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-001-api.mjs'), `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(ran)}, '1'); console.log('PASS ran');\n`);
  const parent = { ...process.env };
  for (const k of [...PORT_VARS, DB_VAR]) delete parent[k];
  const drop = async () => true;
  await assert.rejects(runUseCases(root, parseRegistry(TABLE), 'uc-001', 'api', { parent, drop }), StoryError);
  assert.equal(existsSync(ran), false, 'the script ran before the table was checked');
});

test("a database URL follows make/env.mk: the devcontainer's postgres side container, else this machine's port", () => {
  assert.equal(pgUrl('ops_x', 'postgresql+asyncpg', { OPS_INFRA: 'external', OPS_PG_PORT: '5477' }), 'postgresql+asyncpg://ops:ops@postgres:5432/ops_x');
  const hosted = { OPS_INFRA: 'external', OPS_DATABASE_URL: 'postgresql+asyncpg://ops:ops@localhost:5477/ops_runtime' };
  assert.equal(pgUrl('ops_x', 'postgresql+asyncpg', hosted), 'postgresql+asyncpg://ops:ops@localhost:5477/ops_x');
  assert.equal(pgUrl('postgres', 'postgresql', { OPS_PG_PORT: '6477' }), 'postgresql://ops:ops@localhost:6477/postgres');
  assert.equal(pgUrl('ops_x', 'postgresql+asyncpg', {}), 'postgresql+asyncpg://ops:ops@localhost:5477/ops_x');
});

test('explicit use-case ports and database win, are never dropped, and a chosen port is never a stack port', async () => {
  const given = await isolate({ OPS_USECASE_AGENTS_PORT: '8790', OPS_USECASE_DB: 'mine' });
  assert.equal(given.env.OPS_USECASE_AGENTS_PORT, '8790');
  assert.equal(given.env.OPS_USECASE_DB, 'mine');
  assert.equal(given.ownedDb, undefined);
  const stack = [3016, 3017, 8700, 8720, 8740, 8181, 5477];
  for (const k of PORT_VARS.slice(1)) assert.ok(!stack.includes(Number(given.env[k])) && given.env[k] !== '8790', k);
  // Every service a demo stack starts gets its own port, so two demo runs never share kb-service or the fake OpenAI.
  const ports = PORT_VARS.map((k) => given.env[k]);
  assert.ok(ports.every(Boolean) && new Set(ports).size === PORT_VARS.length, JSON.stringify(ports));
  assert.ok(PORT_VARS.includes('OPS_USECASE_KB_PORT') && PORT_VARS.includes('OPS_USECASE_FAKE_OPENAI_PORT') && PORT_VARS.includes('OPS_USECASE_FILES_PORT'));
});

test('a deployed host starts no stack: no ports are chosen and no database is made', async () => {
  const run = await isolate({ OPS_USECASE_BASE_URL: 'https://staging.example' });
  assert.equal(run.ownedDb, undefined);
  assert.equal(run.env[DB_VAR], undefined);
  assert.ok(PORT_VARS.every((k) => run.env[k] === undefined));
  assert.equal(run.env.OPS_USECASE_BASE_URL, 'https://staging.example');
});

test("a console build is keyed on What's new: a changed entry or roadmap item makes a new build", async () => {
  const { buildKey } = await import('./console-build.ts');
  const root = mkdtempSync(join(tmpdir(), 'console-key-'));
  const app = join(root, 'apps', 'console');
  mkdirSync(join(app, 'src'), { recursive: true });
  mkdirSync(join(root, 'changelog'));
  writeFileSync(join(app, 'src', 'page.tsx'), 'x');
  writeFileSync(join(root, 'changelog', 'a.json'), '{"title":"A"}');
  writeFileSync(join(root, 'roadmap.json'), '[]');
  const before = buildKey(app, {});
  writeFileSync(join(root, 'changelog', 'a.json'), '{"title":"B"}');
  const entryChanged = buildKey(app, {});
  writeFileSync(join(root, 'roadmap.json'), '[{"title":"Next"}]');
  assert.notEqual(entryChanged, before);
  assert.notEqual(buildKey(app, {}), entryChanged);
});

// A use case run against a deployed host: each refusal happens before any script starts.
const DEPLOYED_TABLE = TABLE.replace('| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|', '| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|').replace('| passing |\n| uc-002', '| passing | safe |\n| uc-002');
const STAGING = 'https://acme-web.fly.dev';

function deployedRepo(): { root: string; ran: () => boolean } {
  const root = repo();
  writeFileSync(join(root, 'docs/usecases/README.md'), DEPLOYED_TABLE);
  for (const id of ['uc-001', 'uc-002']) writeFileSync(join(root, `docs/usecases/agents-service/scripts/test-${id}-api.mjs`), `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(join(root, 'ran'))}, '1'); console.log('PASS ran');\n`);
  return { root, ran: () => existsSync(join(root, 'ran')) };
}

async function deployedRun(url: string, uc: string | undefined, layer: string | undefined, staging: string | null = 'acme-web.fly.dev') {
  const { root, ran } = deployedRepo();
  const drop = async () => true;
  const parent = { ...process.env, OPS_USECASE_BASE_URL: url, ...(staging === null ? {} : { OPS_USECASE_STAGING_HOST: staging }) };
  delete (staging === null ? parent : {}).OPS_USECASE_STAGING_HOST;
  const code = await runUseCases(root, parseRegistry(DEPLOYED_TABLE), uc, layer, { parent, drop });
  return { code, ran: ran() };
}

test('the staging host named in the environment runs a use case marked safe', async () => {
  assert.deepEqual(await deployedRun(STAGING, 'uc-001', 'api'), { code: EXIT.ok, ran: true });
});

for (const host of ['https://example.com', 'https://other-web.fly.dev', 'https://acme-web.fly.dev.', 'https://acme-web.fly.dev.evil.example', 'http://acme-web.fly.dev', 'https://acme-web.fly.dev/api', 'https://user@acme-web.fly.dev', 'https://prod-web.fly.dev', 'https://acme-production-web.fly.dev']) {
  test(`a deployed run refuses ${host} before any script starts`, async () => {
    assert.deepEqual(await deployedRun(host, 'uc-001', 'api'), { code: EXIT.usage, ran: false });
  });
}

test('a deployed run refuses the same way on every layer: a use case not marked safe, or a layer its row does not list', async () => {
  for (const layer of ['api', 'sdk', 'cli', 'ui']) assert.deepEqual(await deployedRun(STAGING, 'uc-002', layer), { code: EXIT.usage, ran: false }, layer);
  for (const layer of ['sdk', 'cli', 'ui']) assert.deepEqual(await deployedRun(STAGING, 'uc-001', layer), { code: EXIT.usage, ran: false }, layer);
  assert.deepEqual(await deployedRun(STAGING, 'uc-001', undefined), { code: EXIT.ok, ran: true });
});

test('a row marked safe for named layers runs those and refuses the others, with the one message', async () => {
  const table = DEPLOYED_TABLE.replace('| uc-002 | agents-service | Approval with step-up | api, ui | passing |', '| uc-002 | agents-service | Approval with step-up | api, ui | passing | safe: api |');
  assert.ok(table !== DEPLOYED_TABLE);
  const { root, ran } = deployedRepo();
  writeFileSync(join(root, 'docs/usecases/README.md'), table);
  const run = (layer: string) => runUseCases(root, parseRegistry(table), 'uc-002', layer, { parent: { ...process.env, OPS_USECASE_BASE_URL: STAGING, OPS_USECASE_STAGING_HOST: 'acme-web.fly.dev' }, drop: async () => true });
  assert.equal(await run('ui'), EXIT.usage);
  assert.equal(ran(), false);
  assert.equal(await run('api'), EXIT.ok);
});

test('a staging run is recorded beside the local one with its host and branch, and list and report find each', async () => {
  const { root } = deployedRepo();
  // A script that names scratch() reaches the target as it is, so the local run below needs no database of its own.
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-001-api.mjs'), "/* scratch() */ console.log('PASS ran');\n");
  const git = (...args: string[]) => execFileSync('git', ['-C', root, ...args], { encoding: 'utf8' }).trim();
  git('init', '-q', '-b', 'feat/x');
  git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '--allow-empty', '-m', 'x');
  const registry = parseRegistry(DEPLOYED_TABLE);
  const parent: NodeJS.ProcessEnv = { ...process.env, OPS_USECASE_STAGING_HOST: 'acme-web.fly.dev' };
  delete parent.OPS_EVIDENCE_DIR;
  const dir = join(root, '.logs/usecases/001');
  const read = (name: string) => JSON.parse(readFileSync(join(dir, name), 'utf8'));

  assert.equal(await runUseCases(root, registry, 'uc-001', 'api', { parent: { ...parent, OPS_USECASE_BASE_URL: STAGING }, drop: async () => true }), EXIT.ok);
  const staged = read('api@acme-web.fly.dev.json');
  assert.equal(staged.where, 'acme-web.fly.dev');
  assert.equal(staged.branch, 'feat/x');
  assert.equal(staged.commit, undefined);
  assert.ok(existsSync(join(dir, 'api@acme-web.fly.dev.log')));
  assert.equal(loadGreen(root, 'uc-001', 'api'), undefined);
  // The report reads the newest run, wherever it ran.
  assert.equal(loadRun(root, 'uc-001', 'api')?.where, 'acme-web.fly.dev');

  delete parent.OPS_USECASE_BASE_URL;
  assert.equal(await runUseCases(root, registry, 'uc-001', 'api', { parent, drop: async () => true }), EXIT.ok);
  const local = read('api.json');
  assert.equal(local.where, 'local');
  assert.equal(local.commit, git('rev-parse', 'HEAD'));
  assert.equal(loadGreen(root, 'uc-001', 'api')?.where, 'local');
  assert.equal(loadRun(root, 'uc-001', 'api')?.where, 'local');
  assert.equal(read('api@acme-web.fly.dev.json').at, staged.at);

  const list = async (...args: string[]) => {
    const log = mock.method(console, 'log', () => {});
    try {
      await main(['list', 'agents', '--layer', 'api', ...args], root);
      return log.mock.calls.map((c) => c.arguments.join(' ')).join('\n');
    } finally {
      mock.restoreAll();
    }
  };
  assert.match(await list('--branch', 'feat/x', '--where', 'acme-web.fly.dev'), /uc-001 .* api ok 0d at acme-web\.fly\.dev$/m);
  assert.match(await list('--branch', 'feat/x', '--where', 'local'), /uc-001 .* api ok 0d$/m);
  assert.match(await list('--branch', 'other'), /uc-001 .* not run$/m);
});

test('a deployed run is refused when the staging host is unset or is a pattern', async () => {
  assert.deepEqual(await deployedRun(STAGING, 'uc-001', 'api', null), { code: EXIT.usage, ran: false });
  assert.deepEqual(await deployedRun(STAGING, 'uc-001', 'api', '*-web.fly.dev'), { code: EXIT.usage, ran: false });
  assert.deepEqual(await deployedRun(STAGING, 'uc-001', 'api', '.fly.dev'), { code: EXIT.usage, ran: false });
});

test('a script that gets the plugins path through a shared module is refused when the repo is missing', () => {
  const root = mkdtempSync(join(tmpdir(), 'refusal-'));
  mkdirSync(join(root, 'docs/usecases/lib'), { recursive: true });
  mkdirSync(join(root, 'docs/usecases/x/scripts'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/lib/several_accounts.py'), 'import os\nREPO = os.environ["OPS_PLUGINS_REPO"]\n');
  const script = join(root, 'docs/usecases/x/scripts/test-uc-1-api.py');
  writeFileSync(script, 'import several_accounts\n');
  const env = { OPS_PLUGINS_REPO: join(root, 'missing') };
  assert.match(pluginsRepoRefusal(env, script) ?? '', /plugins repository is not at/);
  writeFileSync(script, 'import json\n');
  assert.equal(pluginsRepoRefusal(env, script), undefined);
});

// A script that dies without printing FAIL (a browser that fails to launch) is one failed check in everything the run
// reports: the summary line, the stories block and the saved run the use case index reads.
const CHAT_DOC = '# Chat\n\nStatus: current. Id: `uc-001`. Service: `agents-service`. Layers: api.\n\n## Stories\n\n| # | Story | Layer | Steps | Proved by |\n|---|---|---|---|---|\n| S1 | A person chats | api | 1 | 1 |\n\n## Steps and expected results\n';

async function runAndRead(layer: Layer, setup: (root: string) => void) {
  const root = repo();
  writeFileSync(join(root, 'docs/usecases/agents-service/chat.md'), CHAT_DOC);
  setup(root);
  const parent = { ...process.env };
  for (const k of [...PORT_VARS, DB_VAR, BASE_URL_VAR]) delete parent[k];
  const evidence = process.env.OPS_EVIDENCE_DIR;
  process.env.OPS_EVIDENCE_DIR = join(root, '.logs/usecases');
  const log = mock.method(console, 'log', () => {});
  try {
    await runUseCases(root, parseRegistry(TABLE), 'uc-001', layer, { parent, drop: async () => true });
    const printed = log.mock.calls.map((c) => c.arguments.join(' ')).join('\n');
    return { printed, saved: loadRun(root, 'uc-001', layer) as SavedRun };
  } finally {
    mock.restoreAll();
    if (evidence === undefined) delete process.env.OPS_EVIDENCE_DIR;
    else process.env.OPS_EVIDENCE_DIR = evidence;
  }
}

/** The check counts each surface shows for one run. */
function counts({ printed, saved }: { printed: string; saved: SavedRun }) {
  return {
    summary: /(\d+ passed, \d+ failed)$/m.exec(printed)?.[1],
    stories: /checks inside: (\d+ of \d+ passed)/.exec(printed)?.[1],
    saved: `${saved.checks.passed.length} passed, ${saved.checks.failed.length} failed`,
  };
}

const apiScript = (body: string) => (root: string) => writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-001-api.mjs'), `${body}\n`);

test('a script that passed a check and then exited 1 without a FAIL line is one failed check, not a clean count', async () => {
  const run = await runAndRead('api', apiScript("console.log('PASS 1 chat answers'); process.exitCode = 1;"));
  assert.deepEqual(counts(run), { summary: '1 passed, 1 failed', stories: '1 of 2 passed', saved: '1 passed, 1 failed' });
});

test('a script that exited 0 with no PASS line is one failed check', async () => {
  const run = await runAndRead('api', apiScript("console.log('started');"));
  assert.deepEqual(counts(run), { summary: '0 passed, 1 failed', stories: '0 of 1 passed', saved: '0 passed, 1 failed' });
});

test('a script killed by a signal after a PASS line is one failed check', async () => {
  const run = await runAndRead('api', apiScript("process.stdout.write('PASS 1 chat answers\\n', () => process.kill(process.pid, 'SIGKILL'));"));
  assert.equal(run.saved.exit, null, 'the script was not killed by a signal');
  assert.deepEqual(counts(run), { summary: '1 passed, 1 failed', stories: '1 of 2 passed', saved: '1 passed, 1 failed' });
});

test('a script that printed its own FAIL line and exited 1 is counted as one failure', async () => {
  const run = await runAndRead('api', apiScript("console.log('PASS 1 a'); console.log('FAIL 2 b: wrong'); process.exitCode = 1;"));
  assert.deepEqual(counts(run), { summary: '1 passed, 1 failed', stories: '1 of 2 passed', saved: '1 passed, 1 failed' });
});

test('a page run that printed its own FAIL line and exited 1 is counted as one failure', async () => {
  // The page's stack cannot start in this repo, so the page run says FAIL itself and exits 1.
  const run = await runAndRead('cli', (root) => {
    mkdirSync(join(root, 'packages/ops_plugins'), { recursive: true });
    writeFileSync(join(root, 'docs/usecases/agents-service/chat-page.md'), '# Chat\n\n| Id | `uc-001` |\n|---|---|\n\n## Steps\n\n### 1. A person asks\n\n```bash tab="CLI"\ntrue\n```\n');
  });
  assert.match(run.printed, /FAIL CLI stack for/);
  const { summary, saved } = counts(run);
  assert.deepEqual({ summary, saved }, { summary: '0 passed, 1 failed', saved: '0 passed, 1 failed' });
});

test('a page stack that stops leaves its whole trace in the log, and no line of the trace counts as a check', async () => {
  const run = await runAndRead('cli', (root) => {
    mkdirSync(join(root, 'docs/usecases/lib'), { recursive: true });
    writeFileSync(join(root, 'docs/usecases/agents-service/chat-page.md'), '# Chat\n\n| Id | `uc-001` |\n|---|---|\n\n## Steps\n\n### 1. A person asks\n\n```bash tab="CLI"\ntrue\n```\n');
    const trace = ['the first line', 'FAIL a line of the trace', ...[3, 4, 5, 6, 7, 8].map((n) => `line ${n}`)];
    mkdirSync(join(root, 'packages/ops_plugins'), { recursive: true });
    writeFileSync(join(root, 'docs/usecases/lib/page_stack.py'), `import sys\nsys.exit(${JSON.stringify(trace.join('\n'))})\n`);
  });
  // The failure's own line keeps only the last five; the lines before them are printed above it, indented.
  assert.match(run.printed, /^  the first line$/m);
  assert.match(run.printed, /^  FAIL a line of the trace$/m);
  const { summary, saved } = counts(run);
  assert.deepEqual({ summary, saved }, { summary: '0 passed, 1 failed', saved: '0 passed, 1 failed' });
});

// A green run has to mean the script's own checks passed. The harness checks things for itself (the console's
// tsconfig is as the run found it); those lines must not stand in for a script's checks.
test('a check the harness makes for itself prints HOUSE, never counts as the script\'s, and still fails the run when it fails', () => {
  const harness = new URL('./harness.ts', import.meta.url).href;
  const run = (body: string) => spawnSync(process.execPath, ['--input-type=module', '-e', `const h = await import(${JSON.stringify(harness)}); ${body}`], { encoding: 'utf8' });
  const onlyHouse = run("h.houseCheck('apps/console/tsconfig.json is as the run found it', true); h.finish();");
  assert.match(onlyHouse.stdout, /^HOUSE apps\/console\/tsconfig\.json is as the run found it$/m, onlyHouse.stderr);
  assert.doesNotMatch(onlyHouse.stdout, /^PASS /m);
  assert.match(onlyHouse.stdout, /^FAIL no checks ran$/m);
  assert.equal(onlyHouse.status, 1);
  const broken = run("h.check('a check of the script', true); h.houseCheck('apps/console/tsconfig.json is as the run found it', false, 'the console server wrote into it'); h.finish();");
  assert.match(broken.stdout, /^PASS a check of the script$/m, broken.stderr);
  assert.match(broken.stdout, /^FAIL apps\/console\/tsconfig\.json is as the run found it: the console server wrote into it$/m);
  assert.equal(broken.status, 1);
});

// A mistyped step name skips every step. The setup check and the check that the page threw nothing still pass on such a
// run, so together they read as a pass.
test('a step filter fails on a name no step has, and a run of no step does not count its page-error check', () => {
  const harness = new URL('./harness.ts', import.meta.url).href;
  const script = `const h = await import(${JSON.stringify(harness)});
    const steps = h.stepFilter('UC000_STEPS');
    h.check('0 setup', true);
    for (const name of ['1 opens', '3 saves', '3b saves again']) if (steps.runs(name)) h.check(name, true);
    steps.noPageErrors([]);
    h.finish();`;
  const run = (asked: string) => {
    const done = spawnSync(process.execPath, ['--input-type=module', '-e', script], { encoding: 'utf8', env: { ...process.env, UC000_STEPS: asked } });
    return { status: done.status, lines: done.stdout.trim().split('\n'), stderr: done.stderr };
  };
  const mistyped = run('99');
  assert.deepEqual(mistyped.lines, ['PASS 0 setup', 'HOUSE no page errors', 'FAIL UC000_STEPS names no step of this script: 99 (steps: 1, 3, 3b)'], mistyped.stderr);
  assert.equal(mistyped.status, 1);
  const half = run('3, 4');
  assert.deepEqual(half.lines, ['PASS 0 setup', 'PASS 3 saves', 'PASS no page errors', 'FAIL UC000_STEPS names no step of this script: 4 (steps: 1, 3, 3b)'], half.stderr);
  assert.equal(half.status, 1);
  const named = run('3b');
  assert.deepEqual(named.lines, ['PASS 0 setup', 'PASS 3b saves again', 'PASS no page errors'], named.stderr);
  assert.equal(named.status, 0);
  // An empty value is an unset one: every step runs.
  const empty = run('');
  assert.deepEqual(empty.lines, ['PASS 0 setup', 'PASS 1 opens', 'PASS 3 saves', 'PASS 3b saves again', 'PASS no page errors'], empty.stderr);
  assert.equal(empty.status, 0);
});

// An error page also draws more than 5 KB and a recording of it also fits in 2 MB, so a ui script whose only checks are
// the harness's screenshot and clip lines would pass on a page that never worked.
test('the harness\'s screenshot and clip checks print HOUSE, so a script with no check of its own still fails', () => {
  const harness = new URL('./harness.ts', import.meta.url).href;
  const dir = mkdtempSync(join(tmpdir(), 'house-media-'));
  mkdirSync(join(dir, 'bin'));
  mkdirSync(join(dir, 'video'));
  writeFileSync(join(dir, 'video', 'run.webm'), 'webm');
  // The last argument ffmpeg gets is the gif it must write.
  writeFileSync(join(dir, 'bin', 'ffmpeg'), '#!/bin/sh\nfor last; do :; done\nhead -c 3000 /dev/zero > "$last"\n', { mode: 0o755 });
  const body = `const h = await import(${JSON.stringify(harness)});
    const page = { setViewportSize: async () => {}, screenshot: async ({ path }) => { (await import('node:fs')).writeFileSync(path, Buffer.alloc(6000)); } };
    await h.shootBothWidths(page, 'house-media', 'home', async () => {});
    h.videoToGif(${JSON.stringify(join(dir, 'video'))}, 'house-media', 'clip', 0, 5000);
    h.finish();`;
  const run = spawnSync(process.execPath, ['--input-type=module', '-e', body], {
    encoding: 'utf8',
    env: { ...process.env, PATH: `${join(dir, 'bin')}:${process.env.PATH}`, OPS_EVIDENCE_DIR: join(dir, 'evidence'), OPS_USECASE_MEDIA: '' },
  });
  assert.match(run.stdout, /^HOUSE screenshot home at 1440$/m, run.stderr);
  assert.match(run.stdout, /^HOUSE screenshot home at 390$/m);
  assert.match(run.stdout, /^HOUSE clip clip is under 15 s and 2 MB$/m);
  assert.doesNotMatch(run.stdout, /^PASS /m);
  assert.match(run.stdout, /^FAIL no checks ran$/m);
  assert.equal(run.status, 1);
});

test('an absence check fails unless the page drew first, and a wait that times out is a failed check', async () => {
  const { absentAfter, waitOrFail } = await import('./harness.ts');
  const log = mock.method(console, 'log', () => {});
  const printed = () => log.mock.calls.map((c) => c.arguments.join(' '));
  const drew = { waitFor: async () => undefined };
  const blank = { waitFor: async () => { throw new Error('Timeout 5000ms exceeded'); } };
  const none = { count: async () => 0 };
  const some = { count: async () => 2 };
  try {
    assert.equal(await absentAfter(drew, none, 'no error banner'), true);
    assert.equal(await absentAfter(blank, none, 'no error banner on a blank page'), false);
    assert.equal(await absentAfter(drew, some, 'no error banner when one shows'), false);
    assert.equal(await waitOrFail('the list loads', async () => undefined), true);
    assert.equal(await waitOrFail('the list loads in time', async () => { throw new Error('Timeout 5000ms exceeded'); }), false);
    assert.deepEqual(printed().filter((l) => /^(PASS|FAIL) /.test(l)).map((l) => l.split(':')[0]), [
      'PASS no error banner',
      'FAIL no error banner on a blank page',
      'FAIL no error banner when one shows',
      'FAIL the list loads in time',
    ]);
    assert.match(printed().find((l) => l.startsWith('FAIL no error banner on a blank page')) ?? '', /did not draw/);
  } finally {
    mock.restoreAll();
  }
});

test('a SKIP line fails the run unless the layer may skip, and the verdict says how many steps did not run', () => {
  const output = 'PASS step 1\nSKIP step 2: needs a real model\nSKIP step 3: needs a real model\n';
  const checks = parseChecks(output);
  assert.deepEqual(checks.skipped, ['step 2: needs a real model', 'step 3: needs a real model']);
  const refused = verdict(0, checks);
  assert.equal(refused.pass, false);
  assert.match(refused.pass ? '' : refused.reason, /2 steps? skipped/);
  assert.equal(verdict(0, checks, { skippable: true }).pass, true);
});

// A script's own SKIP (a second team's account that staging lacks, a real model the demo stack lacks) is a step that did
// not run. It fails the run unless the use case's doc names the layer in its `Skippable layers` row, as a page's does.
test('a script\'s own SKIP line fails the run unless the use case doc marks the layer skippable', async () => {
  const skipping = "console.log('PASS 1 chat answers'); console.log('SKIP 2 the role is not judged: needs a real model');";
  const unmarked = await runAndRead('api', apiScript(skipping));
  assert.match(unmarked.printed, /^FAIL\s+uc-001 api\s+1 step skipped, not checked/m, unmarked.printed);
  const marked = await runAndRead('api', (root) => {
    apiScript(skipping)(root);
    writeFileSync(join(root, 'docs/usecases/agents-service/chat.md'), `${CHAT_DOC}\n## Skipped steps\n\n| Run | |\n|---|---|\n| Skippable layers | api |\n`);
  });
  assert.match(marked.printed, /^PASS\s+uc-001 api\s+1 checks passed, 1 skipped/m, marked.printed);
});

test('PASS beside an UNAVAILABLE layer exits non-zero, so a layer that did not run is never reported as a pass', () => {
  const outcomes: { id: string; layer: string; status: 'PASS' | 'UNAVAILABLE'; detail: string }[] = [
    { id: 'uc-001', layer: 'api', status: 'PASS', detail: '' },
    { id: 'uc-001', layer: 'cli', status: 'UNAVAILABLE', detail: '' },
  ];
  assert.equal(exitFor(outcomes), EXIT.unavailable);
});

// A warning that lets a broken run go on hides the cause of the next red.
test('a failed sweep, migration check or database drop fails the run', async () => {
  for (const [what, deps, pinned] of [
    ['sweep', { sweep: async () => false }, false],
    ['migration check', { rebuild: async () => false }, true],
    ['database drop', { drop: async () => false }, false],
  ] as const) {
    const root = repo();
    writeFileSync(join(root, 'docs/usecases/agents-service/chat.md'), CHAT_DOC);
    apiScript("console.log('PASS 1 chat answers');")(root);
    const parent = { ...process.env };
    for (const k of [...PORT_VARS, DB_VAR, BASE_URL_VAR]) delete parent[k];
    if (pinned) parent[DB_VAR] = 'ops_usecase_pinned';
    const evidence = process.env.OPS_EVIDENCE_DIR;
    process.env.OPS_EVIDENCE_DIR = join(root, '.logs/usecases');
    mock.method(console, 'log', () => {});
    mock.method(console, 'error', () => {});
    try {
      const code = await runUseCases(root, parseRegistry(TABLE), 'uc-001', 'api', { parent, drop: async () => true, ...deps });
      assert.equal(code, EXIT.failed, `a failed ${what} printed a warning and the run exited ${code}`);
    } finally {
      mock.restoreAll();
      if (evidence === undefined) delete process.env.OPS_EVIDENCE_DIR;
      else process.env.OPS_EVIDENCE_DIR = evidence;
    }
  }
});
