import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { spawn, spawnSync } from 'node:child_process';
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

function oldLock(lock: string, ageMs: number): void {
  mkdirSync(lock);
  const t = (Date.now() - ageMs) / 1000;
  utimesSync(lock, t, t);
}

test('a build lock untouched for over 30 seconds is taken over; a fresher one is not', () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  // A dropped box connection kills the build, and its lock stops being refreshed.
  const dead = join(dir, 'console-build-dead.lock');
  oldLock(dead, 60_000);
  assert.equal(claimLock(dead), true);
  assert.equal(readFileSync(join(dead, 'owner'), 'utf8').trim(), String(process.pid));
  const live = join(dir, 'console-build-live.lock');
  oldLock(live, 10_000);
  assert.equal(claimLock(live), false);
  rmSync(dir, { recursive: true, force: true });
});

// A build that runs longer than the stale window while its holder is alive (a slow box, a long page-data step) lost its
// lock to a second builder, which then built into the same folder and deleted it when it failed.
test('a build lock whose owner is alive is never taken over, however long since its last beat; a dead owner\'s is', () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  const alive = join(dir, 'console-build-alive.lock');
  mkdirSync(alive);
  writeFileSync(join(alive, 'owner'), `${process.ppid}\n`);
  // Set after the owner file is written: adding a file to a directory moves the directory's own time.
  const tenMinutesAgo = (Date.now() - 10 * 60_000) / 1000;
  utimesSync(alive, tenMinutesAgo, tenMinutesAgo);
  assert.equal(claimLock(alive), false);
  assert.equal(readFileSync(join(alive, 'owner'), 'utf8').trim(), String(process.ppid));
  const gone = spawnSync(process.execPath, ['-e', '']);
  const dead = join(dir, 'console-build-dead.lock');
  mkdirSync(dead);
  writeFileSync(join(dead, 'owner'), `${gone.pid}\n`);
  assert.equal(claimLock(dead), true);
  assert.equal(readFileSync(join(dead, 'owner'), 'utf8').trim(), String(process.pid));
  rmSync(dir, { recursive: true, force: true });
});

const CLAIMER = `
import { claimLock } from ${JSON.stringify(new URL('./console-build.ts', import.meta.url).href)};
const at = Number(process.argv[2]);
while (Date.now() < at) {}
process.stdout.write(String(claimLock(process.argv[1])));
// Stays alive until the test closes its stdin: a run that has claimed the lock and exited leaves a dead owner, which a
// later starter rightly takes over, so a winner that exits makes a second winner.
process.stdin.resume();
`;

interface Claim {
  answer: Promise<string>;
  release: () => void;
}

/** One run of the race. It answers `true` or `false`, or how it ended when it did neither. */
function claimer(lock: string, at: number): Claim {
  const child = spawn(process.execPath, ['--input-type=module', '-e', CLAIMER, lock, String(at)], { stdio: 'pipe' });
  const answer = new Promise<string>((done) => {
    let out = '';
    let err = '';
    child.stderr.on('data', (b) => (err += b));
    child.stdout.on('data', (b) => {
      out += b;
      if (out === 'true' || out === 'false') done(out);
    });
    child.on('error', (e) => done(`did not start: ${e.message}`));
    child.on('close', (code, signal) => done(`exit code ${code}, signal ${signal}, printed ${JSON.stringify(out)}, error output: ${err.trim() || 'none'}`));
  });
  return { answer, release: () => child.stdin.end() };
}

test('of several live runs racing for one stale lock, exactly one takes it', { timeout: 60_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'build-lock-'));
  // Eight at once: with two, the window between one run's stale check and its rename was too short to hit on a fast Mac.
  for (let i = 0; i < 5; i++) {
    const lock = join(dir, `console-build-${i}.lock`);
    oldLock(lock, 60_000);
    const at = Date.now() + 800;
    // One run starts 500 ms after the rest, every time, so it looks at the lock once the winner has claimed it.
    const claims = Array.from({ length: 8 }, (_, n) => claimer(lock, n === 0 ? at + 500 : at));
    const won = await Promise.all(claims.map((c) => c.answer));
    for (const c of claims) c.release();
    // A run whose fresh lock another moved aside dies writing its owner file and prints nothing.
    assert.ok(won.every((w) => w === 'true' || w === 'false'), `trial ${i}: a run did not answer:\n${won.join('\n')}`);
    assert.equal(won.filter((w) => w === 'true').length, 1, `trial ${i}: ${won.join(' ')}`);
  }
  rmSync(dir, { recursive: true, force: true });
});

test('a ui run takes over a stale build lock instead of waiting out 15 minutes', { timeout: 60_000 }, async () => {
  const root = mkdtempSync(join(tmpdir(), 'build-root-'));
  const appDir = join(root, 'apps/console');
  mkdirSync(join(appDir, 'node_modules/.cache'), { recursive: true });
  writeFileSync(join(appDir, 'tsconfig.json'), '{}');
  const lock = join(appDir, `node_modules/.cache/console-build-${buildKey(appDir, {})}.lock`);
  oldLock(lock, 60_000);
  // The fake console has no next, so the build it now starts fails at once rather than the run waiting.
  await assert.rejects(ensureConsoleBuild(root, {}, { PATH: process.env.PATH }, join(root, 'logs')));
  assert.ok(!existsSync(lock), 'the run releases the lock it took over');
  rmSync(root, { recursive: true, force: true });
});
