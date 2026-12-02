import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { spawn } from 'node:child_process';
import { buildKey, claimLock, ensureConsoleBuild, pruneOld } from './console-build.ts';

const DAY = 86_400_000;

function cache(ages: Record<string, number>, now: number): string {
  const dir = mkdtempSync(join(tmpdir(), 'build-cache-'));
  for (const [key, age] of Object.entries(ages)) {
    const build = join(dir, `console-build-${key}`);
    mkdirSync(build);
    writeFileSync(join(dir, `tsconfig-build-${key}.json`), '{}');
    const when = new Date(now - age);
    utimesSync(build, when, when);
  }
  return dir;
}

test('only the newest builds under a day old stay, the current one always, and their tsconfigs go with the rest', () => {
  const now = Date.now();
  const dir = cache({ a: 1000, b: 2000, c: 3000, d: 4000, e: 5000, old: 2 * DAY, current: 3 * DAY }, now);
  const removed = pruneOld(dir, 'node_modules/.cache/console-build-current', now);
  assert.deepEqual(removed.sort(), ['console-build-d', 'console-build-e', 'console-build-old']);
  for (const key of ['a', 'b', 'c', 'current']) assert.ok(existsSync(join(dir, `console-build-${key}`)), key);
  for (const key of ['d', 'e', 'old']) {
    assert.ok(!existsSync(join(dir, `console-build-${key}`)), key);
    assert.ok(!existsSync(join(dir, `tsconfig-build-${key}.json`)), `${key} tsconfig`);
  }
  assert.ok(existsSync(join(dir, 'tsconfig-build-a.json')));
  rmSync(dir, { recursive: true, force: true });
});

test('a build being made (its lock beside it) is never pruned', () => {
  const now = Date.now();
  const dir = cache({ a: 1000 }, now);
  mkdirSync(join(dir, 'console-build-busy.lock'));
  assert.deepEqual(pruneOld(dir, 'x', now), []);
  rmSync(dir, { recursive: true, force: true });
});

test('a build lock left by a run that died is taken over; a live run keeps its lock', () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  const dead = join(dir, 'console-build-dead.lock');
  mkdirSync(dead);
  // A pid no process holds: a dropped box connection kills the build and leaves its lock behind.
  writeFileSync(join(dead, 'owner'), '2147483646\n');
  assert.equal(claimLock(dead), true);
  assert.equal(readFileSync(join(dead, 'owner'), 'utf8').trim(), String(process.pid));
  const live = join(dir, 'console-build-live.lock');
  mkdirSync(live);
  writeFileSync(join(live, 'owner'), `${process.ppid}\n`);
  assert.equal(claimLock(live), false);
  rmSync(dir, { recursive: true, force: true });
});

test('a lock with no owner yet, or an empty owner file, is taken over only once it is older than a minute', () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  const lock = join(dir, 'console-build-x.lock');
  mkdirSync(lock);
  const now = Date.now();
  // Between mkdir and writing its owner the holder is alive; a lock that old with no owner was left by an older runner.
  assert.equal(claimLock(lock, now), false);
  // writeFileSync truncates before it writes, so a reader can meet an empty owner file mid-write.
  writeFileSync(join(lock, 'owner'), '');
  assert.equal(claimLock(lock, now), false);
  utimesSync(lock, (now - 120_000) / 1000, (now - 120_000) / 1000);
  assert.equal(claimLock(lock, now), true);
  rmSync(dir, { recursive: true, force: true });
});

const CLAIMER = `
import { claimLock } from ${JSON.stringify(new URL('./console-build.ts', import.meta.url).href)};
const at = Number(process.argv[2]);
while (Date.now() < at) {}
process.stdout.write(String(claimLock(process.argv[1])));
setTimeout(() => {}, 1500);
`;

function claimer(lock: string, at: number): Promise<string> {
  return new Promise((done) => {
    const child = spawn(process.execPath, ['--input-type=module', '-e', CLAIMER, lock, String(at)], { stdio: ['ignore', 'pipe', 'inherit'] });
    let out = '';
    child.stdout.on('data', (b) => (out += b));
    child.on('exit', () => done(out));
  });
}

test('of two live runs racing for one dead lock, exactly one takes it', { timeout: 120_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  for (let i = 0; i < 10; i++) {
    const lock = join(dir, `console-build-${i}.lock`);
    mkdirSync(lock);
    writeFileSync(join(lock, 'owner'), '2147483646\n');
    const at = Date.now() + 700;
    const won = await Promise.all([claimer(lock, at), claimer(lock, at)]);
    assert.deepEqual(won.sort(), ['false', 'true'], `trial ${i}`);
  }
  rmSync(dir, { recursive: true, force: true });
});

test('a ui run takes over a dead build lock instead of waiting out 15 minutes', { timeout: 60_000 }, async () => {
  const root = mkdtempSync(join(tmpdir(), 'build-root-'));
  const appDir = join(root, 'apps/console');
  mkdirSync(join(appDir, 'node_modules/.cache'), { recursive: true });
  writeFileSync(join(appDir, 'tsconfig.json'), '{}');
  const lock = join(appDir, `node_modules/.cache/console-build-${buildKey(appDir, {})}.lock`);
  mkdirSync(lock);
  writeFileSync(join(lock, 'owner'), '2147483646\n');
  // The fake console has no next, so the build it now starts fails at once rather than the run waiting.
  await assert.rejects(ensureConsoleBuild(root, {}, { PATH: process.env.PATH }, join(root, 'logs')));
  assert.ok(!existsSync(lock), 'the run releases the lock it took over');
  rmSync(root, { recursive: true, force: true });
});
