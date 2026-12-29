// A ui script on a deployed app that is stopped still ends through its own clean-up. Real processes, by failure mode: the
// signal ends the script before its `finally` blocks run, a second signal cuts the clean-up short, a Ctrl-C reaches the
// sweep's own process, the runner ends first or goes on to the next use case, and a stopped run reads as a pass.
import assert from 'node:assert/strict';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

const SRC = import.meta.dirname;
const TABLE = `# Use cases

| Id | Service | Title | Layers | Status | Deployed |
|---|---|---|---|---|---|
| uc-002 | console | A stopped run | ui | passing | safe |
| uc-003 | console | The next run | ui | passing | safe |
`;

/** Waits on a page that never answers, puts back in half a second, then sweeps, as the marked scripts do. */
const SCRIPT = `
import { appendFileSync } from 'node:fs';
import { closeOnStop, runShielded, unwindingOnStop } from '${join(SRC, 'deployed-stop.ts')}';
const mark = (what) => appendFileSync(process.env.MARKS, what + '\\n');
const SWEEP = "const { appendFileSync } = require('node:fs'); appendFileSync(process.env.MARKS, 'sweeping\\\\n'); setTimeout(() => appendFileSync(process.env.MARKS, 'swept\\\\n'), 800);";
let closed;
const browser = closeOnStop({ close: async () => closed?.(new Error('the browser is closed')) });
try {
  await unwindingOnStop(async () => {
    try {
      console.log('PASS 1 the first step');
      mark('waiting');
      await new Promise((_, reject) => { closed = reject; setTimeout(() => undefined, 30_000); });
    } catch (e) {
      mark('body ended');
    } finally {
      await new Promise((r) => setTimeout(r, 500));
      mark('put back');
    }
  });
} finally {
  runShielded([process.execPath, '-e', SWEEP], process.cwd());
}
`;

const RUNNER = `
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from '${join(SRC, 'cli.ts')}';
import { parseRegistry } from '${join(SRC, 'registry.ts')}';
const root = process.env.FIXTURE_ROOT;
process.exitCode = await test(root, parseRegistry(readFileSync(join(root, 'docs/usecases/README.md'), 'utf8')), undefined, 'ui', { parent: process.env, drop: async () => true });
`;

/** Runs the two use cases, stops them at the first one's wait with `stop`, and gives what was done until the end. */
async function stopped(stop: (runner: ChildProcess, reached: (mark: string) => Promise<void>) => Promise<void>): Promise<{ marks: string[]; code: number | null; out: string }> {
  const root = mkdtempSync(join(tmpdir(), 'deployed-stop-'));
  const scripts = join(root, 'docs/usecases/console/scripts');
  mkdirSync(scripts, { recursive: true });
  mkdirSync(join(root, 'apps/console'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/README.md'), TABLE);
  for (const uc of ['uc-002', 'uc-003']) writeFileSync(join(scripts, `test-${uc}-ui.mjs`), SCRIPT);
  writeFileSync(join(root, 'runner.mjs'), RUNNER);
  const marks = join(root, 'marks');
  const read = () => (existsSync(marks) ? readFileSync(marks, 'utf8').trim().split('\n') : []);
  const env = { PATH: process.env.PATH, FIXTURE_ROOT: root, MARKS: marks, OPS_ENV: 'staging', OPS_USECASE_BASE_URL: 'https://acme-web.fly.dev', OPS_USECASE_STAGING_HOST: 'acme-web.fly.dev' };
  // A group of its own, as a terminal gives a command, so a test can signal all of it.
  const runner = spawn(process.execPath, [join(root, 'runner.mjs')], { env, stdio: ['ignore', 'pipe', 'pipe'], detached: true });
  let out = '';
  runner.stdout.on('data', (c: Buffer) => (out += c.toString()));
  runner.stderr.on('data', (c: Buffer) => (out += c.toString()));
  const ended = new Promise<number | null>((r) => runner.on('close', r));
  const reached = async (mark: string) => {
    for (const end = Date.now() + 30_000; !read().includes(mark); await new Promise((r) => setTimeout(r, 50))) assert.ok(Date.now() < end, `never reached "${mark}": ${out}`);
  };
  await reached('waiting');
  await stop(runner, reached);
  return { code: await ended, marks: read(), out };
}

const CLEANED = ['waiting', 'body ended', 'put back', 'sweeping', 'swept'];

test('a stopped run puts back and sweeps before the runner ends, once, and starts nothing more', { timeout: 60_000 }, async () => {
  const { marks, code, out } = await stopped(async (runner) => {
    runner.kill('SIGTERM');
    await new Promise((r) => setTimeout(r, 200));
    runner.kill('SIGTERM');
  });
  assert.deepEqual(marks, CLEANED, out);
  assert.equal(code, 143, out);
  assert.match(out, /FAIL\s+uc-002 ui/);
});

test('a second Ctrl-C during the sweep lets it finish', { timeout: 60_000 }, async () => {
  const { marks, code, out } = await stopped(async (runner, reached) => {
    process.kill(-runner.pid!, 'SIGINT');
    await reached('sweeping');
    process.kill(-runner.pid!, 'SIGINT');
  });
  assert.deepEqual(marks, CLEANED, out);
  assert.equal(code, 130, out);
});
