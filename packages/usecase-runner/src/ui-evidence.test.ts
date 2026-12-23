// A ui use case run records one video and one trace per browser context, through the harness's chromium, in the run's
// evidence folder, and `make uc` (what make box-uc runs on the box) reaches an old .mjs use case instead of "No tests found".
// The fixture is a tiny script against a static page: no stack, no database of its own.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { basename, join, resolve } from 'node:path';
import { after, before, mock, test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { BASE_URL_VAR, DB_VAR, PORT_VARS } from './isolation.ts';
import { test as runUseCases } from './cli.ts';
import { parseRegistry } from './registry.ts';
import { EXIT } from './report.ts';

const CHECKOUT = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../..');
const HARNESS = pathToFileURL(join(CHECKOUT, 'packages/usecase-runner/src/harness.ts')).href;

// Two contexts, one browser. FIXTURE_MODE=fail makes the second context's check fail; none opens no browser at all.
// The browser is closed in a finally, the way the repo's ui scripts end.
const FIXTURE = `import { check, chromium, finish } from ${JSON.stringify(HARNESS)};
const mode = process.env.FIXTURE_MODE;
if (mode === 'none') {
  check('nothing to look at', true);
  finish();
}
const browser = await chromium.launch();
try {
  for (const name of ['first', 'second']) {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto(process.env.FIXTURE_URL);
    await page.waitForTimeout(700);
    const heading = await page.textContent('h1');
    check(\`the \${name} context shows the heading\`, heading === (mode === 'fail' && name === 'second' ? 'not this' : 'hello'));
  }
} finally {
  await browser.close();
}
finish();
`;

const REGISTRY_HEAD = `# Use cases

| Id | Service | Title | Layers | Status |
|---|---|---|---|---|
`;
const ROW = '| uc-9001 | agents-service | A page shows its heading | ui | passing |';

let server: Server;
let pageUrl: string;
before(async () => {
  server = createServer((_req, res) => res.writeHead(200, { 'content-type': 'text/html' }).end('<!doctype html><title>t</title><h1>hello</h1>'));
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  pageUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
});
after(() => server.close());

function files(dir: string): string[] {
  try {
    return readdirSync(dir, { recursive: true, withFileTypes: true }).filter((e) => e.isFile()).map((e) => join(e.parentPath, e.name));
  } catch {
    return [];
  }
}
const videos = (paths: string[]) => paths.filter((p) => p.endsWith('.webm'));
const traces = (paths: string[]) => paths.filter((p) => p.endsWith('.zip'));

/** Runs the fixture as uc-9001's ui script through the runner's own test(), and returns what it left in the evidence folder. */
async function run(mode: 'pass' | 'fail' | 'none') {
  const root = mkdtempSync(join(tmpdir(), 'ucv-'));
  mkdirSync(join(root, 'docs/usecases/agents-service/scripts'), { recursive: true });
  mkdirSync(join(root, 'apps/console'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/README.md'), `${REGISTRY_HEAD}${ROW}\n`);
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-9001-ui.mjs'), FIXTURE);
  const evidence = join(root, 'evidence');
  const parent: NodeJS.ProcessEnv = { ...process.env, OPS_EVIDENCE_DIR: evidence, FIXTURE_MODE: mode, FIXTURE_URL: pageUrl };
  for (const k of [...PORT_VARS, DB_VAR, BASE_URL_VAR]) delete parent[k];
  mock.method(console, 'log', () => {});
  mock.method(console, 'error', () => {});
  try {
    const code = await runUseCases(root, parseRegistry(`${REGISTRY_HEAD}${ROW}\n`), 'uc-9001', 'ui', { parent, drop: async () => true });
    return { code, left: files(evidence) };
  } finally {
    mock.restoreAll();
  }
}

test('a ui use case run leaves one video and one trace for each browser context in its evidence folder', async () => {
  const { code, left } = await run('pass');
  assert.equal(code, EXIT.ok);
  assert.equal(videos(left).length, 2, `videos: ${left.join(', ')}`);
  assert.equal(traces(left).length, 2, `traces: ${left.join(', ')}`);
  for (const p of [...videos(left), ...traces(left)]) assert.ok(statSync(p).size > 0, `${p} is empty`);
});

test('a run whose check failed still keeps both the videos and the traces', async () => {
  const { code, left } = await run('fail');
  assert.equal(code, EXIT.failed);
  assert.equal(videos(left).length, 2, `videos: ${left.join(', ')}`);
  assert.equal(traces(left).length, 2, `traces: ${left.join(', ')}`);
});

test('a run that opens no browser leaves no video and no empty file', async () => {
  const { code, left } = await run('none');
  assert.equal(code, EXIT.ok);
  assert.deepEqual(videos(left), []);
  assert.deepEqual(traces(left), []);
  assert.deepEqual(left.filter((p) => statSync(p).size === 0), []);
});

// make box-uc runs `make uc UC=… TARGET=local LAYER=ui OUT=test-results/report.json` in the box's checkout and copies back
// test-results and packages/usecase-bdd/test-results; nothing else comes back to .logs/uc/.
test('make uc on an old use case id runs its .mjs script and leaves its video and trace where box-uc copies from', async () => {
  // The run writes the README row, the script and test-results into its tree, so it runs in a copy of the checkout in a
  // temp dir; the checkout's own README and test-results are never touched. The installed packages are linked, not copied.
  const copy = mkdtempSync(join(tmpdir(), 'ucmake-'));
  cpSync(CHECKOUT, copy, {
    recursive: true,
    verbatimSymlinks: true,
    filter: (src) => !['.git', 'node_modules', 'test-results', '.cl'].includes(basename(src)) || src.includes('/packages/'),
  });
  symlinkSync(join(CHECKOUT, 'node_modules'), join(copy, 'node_modules'));
  const readme = join(copy, 'docs/usecases/README.md');
  const script = join(copy, 'docs/usecases/agents-service/scripts/test-uc-9001-ui.mjs');
  const results = [join(copy, 'test-results'), join(copy, 'packages/usecase-bdd/test-results')];
  for (const d of results) rmSync(d, { recursive: true, force: true });
  mkdirSync(results[0]!); // the box's script makes it before the run
  writeFileSync(readme, `${readFileSync(readme, 'utf8').replace(/\n*$/, '')}\n${ROW}\n`);
  writeFileSync(script, FIXTURE);
  try {
    const env: NodeJS.ProcessEnv = { ...process.env, FIXTURE_MODE: 'pass', FIXTURE_URL: pageUrl };
    for (const k of [...PORT_VARS, DB_VAR, BASE_URL_VAR, 'OPS_EVIDENCE_DIR']) delete env[k];
    const out = await new Promise<string>((done) =>
      execFile('make', ['-C', copy, 'uc', 'UC=uc-9001', 'TARGET=local', 'LAYER=ui', 'OUT=test-results/report.json'], { env, timeout: 240_000 }, (_e, stdout, stderr) => done(`${stdout}\n${stderr}`)),
    );
    assert.doesNotMatch(out, /No tests found/);
    assert.match(out, /PASS the first context shows the heading/);
    const left = results.flatMap(files);
    assert.equal(videos(left).length, 2, `videos: ${left.join(', ')}`);
    assert.equal(traces(left).length, 2, `traces: ${left.join(', ')}`);
  } finally {
    rmSync(copy, { recursive: true, force: true });
  }
});
