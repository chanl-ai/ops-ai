// A kept watched run (make usecase-watch KEEP=1) that is stopped leaves nothing behind. Real processes: the runner
// under scripts/at-most.py as make starts it, a script with two stacks whose stop takes four seconds, and a stop sent
// after the terminal is gone. By failure mode: the slot wrapper kills the run before its clean-up ends, the database
// drop waits for that clean-up and is cut with it, the script starts its next stack after the stop, a second copy of
// the same stop kills the script mid clean-up, the lost terminal crashes the runner before the drop, and a run that
// reaches its limit goes on to its next stack and keeps the slot.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { test } from 'node:test';

const SRC = import.meta.dirname;
const REPO = resolve(SRC, '../../..');
const TABLE = `# Use cases

| Id | Service | Title | Layers | Status |
|---|---|---|---|---|
| uc-002 | agents-service | A kept run | ui | passing |
`;

/** The script: two stacks one after the other, each held, each taking four seconds to stop. */
const SCRIPT = `
import { appendFileSync } from 'node:fs';
import { endingOnStop, keepFrom, keeping } from '${join(SRC, 'watch.ts')}';
const mark = (what) => appendFileSync(process.env.MARKS, what + ' ' + Date.now() + '\\n');
mark('script ' + process.pid);
for (const n of [1, 2]) {
  await endingOnStop(async () => {
    mark('stack ' + n + ' started');
    try {
      await keeping(async (defer) => {
        defer(async () => mark('page closed'));
        console.log('PASS body ' + n);
        if (process.env.BODY_FAILS) throw new Error('the body failed in stack ' + n);
      }, { ...keepFrom(process.env), signals: process, say: console.log });
    } finally {
      await new Promise((r) => setTimeout(r, 4000));
      mark('stack ' + n + ' stopped');
    }
  });
}
`;

/** The runner, as scripts/usecase.mjs runs `watch`, with a drop that only records when it was asked. */
const RUNNER = `
import { appendFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from '${join(SRC, 'cli.ts')}';
import { parseRegistry } from '${join(SRC, 'registry.ts')}';
import { watch } from '${join(SRC, 'watch.ts')}';
const root = process.env.FIXTURE_ROOT;
const mark = (what) => appendFileSync(process.env.MARKS, what + ' ' + Date.now() + '\\n');
mark('runner ' + process.pid);
const registry = parseRegistry(readFileSync(join(root, 'docs/usecases/README.md'), 'utf8'));
const free = { busy: async () => false, holder: () => undefined, stack: () => false, chrome: async () => true, watching: () => undefined };
const deps = { parent: process.env, drop: async () => (mark('dropped'), true) };
process.exitCode = await watch(process.env, free, () => test(root, registry, 'uc-002', 'ui', deps));
mark('runner ended');
`;

function marks(file: string): Map<string, number> {
  const found = new Map<string, number>();
  if (!existsSync(file)) return found;
  for (const line of readFileSync(file, 'utf8').split('\n').filter(Boolean)) {
    const at = line.lastIndexOf(' ');
    const what = line.slice(0, at);
    if (/^(script|runner) \d+$/.test(what)) found.set(what.split(' ')[0]!, Number(what.split(' ')[1]));
    else if (!found.has(what)) found.set(what, Number(line.slice(at + 1)));
  }
  return found;
}

const alive = (pid: number | undefined): boolean => {
  if (!pid) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

async function until(done: () => boolean, ms: number): Promise<boolean> {
  for (const end = Date.now() + ms; Date.now() < end; ) {
    if (done()) return true;
    await new Promise((r) => setTimeout(r, 100));
  }
  return done();
}

/** A fixture root with the two-stack script, and the environment make usecase-watch KEEP=1 gives the run. */
function fixture(): { file: string; root: string; env: NodeJS.ProcessEnv & { OPS_USECASE_WATCH_LOCK: string } } {
  const root = mkdtempSync(join(tmpdir(), 'uc-watch-stop-'));
  mkdirSync(join(root, 'docs/usecases/agents-service/scripts'), { recursive: true });
  mkdirSync(join(root, 'services/agents-service'), { recursive: true });
  mkdirSync(join(root, 'apps/console'), { recursive: true });
  writeFileSync(join(root, 'docs/usecases/README.md'), TABLE);
  writeFileSync(join(root, 'docs/README.md'), '| `usecases/README.md` | Registry |\n');
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-002-ui.mjs'), SCRIPT);
  writeFileSync(join(root, 'runner.ts'), RUNNER);
  const file = join(root, 'marks');
  const env = {
    ...process.env,
    MARKS: file,
    FIXTURE_ROOT: root,
    OPS_SLOT_DIR: join(root, 'slots'),
    OPS_EVIDENCE_DIR: join(root, 'evidence'),
    OPS_USECASE_KEEP: '1',
    OPS_USECASE_CHROME_URL: 'http://127.0.0.1:9',
    // What make usecase-watch KEEP=1 gives the slot wrapper (make/usecase.mk).
    OPS_SLOT_GRACE_S: '40',
    OPS_USECASE_WATCH_LOCK: join(root, 'watch.pid'),
    OPS_SLOT_HELD: '',
  };
  return { file, root, env };
}

function start(root: string, env: NodeJS.ProcessEnv) {
  return spawn('python3', [join(REPO, 'scripts/at-most.py'), '1', 'usecase', '--', process.execPath, join(root, 'runner.ts')], { env, stdio: ['ignore', 'pipe', 'pipe'] });
}

function killAll(file: string, wrapper: { pid?: number }): void {
  const seen = marks(file);
  for (const pid of [seen.get('script'), seen.get('runner'), wrapper.pid]) {
    try {
      if (pid) process.kill(pid, 'SIGKILL');
    } catch {
      // gone
    }
  }
}

test('a kept run that reaches its limit cleans up and ends without starting its next stack', { timeout: 90_000 }, async () => {
  const { file, root, env } = fixture();
  const wrapper = start(root, { ...env, OPS_USECASE_KEEP_LIMIT_S: '1', BODY_FAILS: '1' });
  let printed = '';
  wrapper.stdout.on('data', (c: Buffer) => (printed += c.toString()));
  wrapper.stderr.on('data', (c: Buffer) => (printed += c.toString()));
  try {
    assert.ok(await until(() => wrapper.exitCode !== null || wrapper.signalCode !== null, 40_000), `the run did not end at its limit:\n${printed}`);
    const names = [...marks(file).keys()];
    assert.ok(names.includes('stack 1 stopped'), `the first stack was not stopped: ${names.join(', ')}`);
    assert.ok(!names.includes('stack 2 started'), `the script went on to its next stack after the limit: ${names.join(', ')}`);
    assert.ok(names.includes('dropped') && names.includes('runner ended'), `the runner did not finish: ${names.join(', ')}`);
    assert.match(printed, /^the time limit ended this kept run/m, 'nothing said that the time limit ended the run');
    assert.match(printed, /^FAIL\s+uc-002 ui\s+script exited 124/m, 'a run the limit ended read as a pass although its later stacks never ran');
    assert.doesNotMatch(printed, /^PASS\s+uc-002 ui/m);
    assert.match(printed, /Error: the body failed in stack 1/, 'the script failed and the log names only the limit');
    assert.equal(existsSync(env.OPS_USECASE_WATCH_LOCK), false, 'the lock was left behind');
  } finally {
    killAll(file, wrapper);
  }
});

test('a kept run stopped after its terminal is gone cleans up, drops its database and starts nothing more', { timeout: 90_000 }, async () => {
  const { file, root, env } = fixture();
  const wrapper = start(root, env);
  let printed = '';
  wrapper.stdout.on('data', (c: Buffer) => (printed += c.toString()));
  wrapper.stderr.on('data', (c: Buffer) => (printed += c.toString()));
  try {
    assert.ok(await until(() => printed.includes('kept:'), 30_000), `the run was never held:\n${printed}`);
    // The terminal goes: nothing reads the run's output any more, and the session's hang-up arrives.
    wrapper.stdout.destroy();
    wrapper.stderr.destroy();
    const stopped = Date.now();
    wrapper.kill('SIGHUP');
    await until(() => wrapper.exitCode !== null || wrapper.signalCode !== null, 45_000);
    // The wrapper's grace is a limit, not a wait: a run that has cleaned up and ended frees its slot at once.
    assert.ok(Date.now() - stopped < 15_000, `the slot wrapper waited ${Date.now() - stopped} ms for a run that had ended`);
    const seen = marks(file);
    await until(() => !alive(seen.get('script')) && !alive(seen.get('runner')), 10_000);
    const after = marks(file);
    const names = [...after.keys()];
    assert.ok(names.includes('page closed'), `the kept page was not closed: ${names.join(', ')}`);
    assert.ok(names.includes('stack 1 stopped'), `the stack's four second stop was cut: ${names.join(', ')}`);
    assert.ok(names.includes('dropped'), `the database was not dropped: ${names.join(', ')}`);
    assert.ok((after.get('dropped') ?? Infinity) - stopped < 2_500, 'the drop waited for the script to end instead of starting at the stop');
    assert.ok(!names.includes('stack 2 started'), 'the script went on to its next stack after the stop');
    assert.ok(names.includes('runner ended'), `the runner did not reach its end: ${names.join(', ')}`);
    assert.equal(alive(after.get('script')), false, 'the script is still running');
    assert.equal(alive(after.get('runner')), false, 'the runner is still running');
    assert.equal(existsSync(env.OPS_USECASE_WATCH_LOCK), false, 'the lock was left behind');
  } finally {
    killAll(file, wrapper);
  }
});
