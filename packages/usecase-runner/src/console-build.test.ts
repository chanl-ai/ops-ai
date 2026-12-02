import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { claimLock, pruneOld } from './console-build.ts';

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

test('a lock with no owner yet is taken over only once it is older than a minute', () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  const lock = join(dir, 'console-build-x.lock');
  mkdirSync(lock);
  const now = Date.now();
  // Between mkdir and writing its owner the holder is alive; a lock that old with no owner was left by an older runner.
  assert.equal(claimLock(lock, now), false);
  utimesSync(lock, (now - 120_000) / 1000, (now - 120_000) / 1000);
  assert.equal(claimLock(lock, now), true);
  rmSync(dir, { recursive: true, force: true });
});
