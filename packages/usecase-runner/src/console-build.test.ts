import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { spawn, spawnSync } from 'node:child_process';
import { claimLock, ensureConsoleBuild, materializeConsoleBuild, placeholder, pruneOld } from './console-build.ts';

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
  // No program is on the PATH, so a build fails at once rather than the run waiting.
  const build = () => ensureConsoleBuild(root, {}, { PATH: join(root, 'no-programs') }, join(root, 'logs'));
  await assert.rejects(build());
  const lock = join(appDir, 'node_modules/.cache/console-build-checkout.lock');
  oldLock(lock, 60_000);
  await assert.rejects(build());
  assert.ok(!existsSync(lock), 'the run releases the lock it took over');
  rmSync(root, { recursive: true, force: true });
});

/** Every service address the console reads: a build carries a stand-in for each, whichever of them a run has. */
const ADDRESSES = [
  ...['PLATFORM', 'CHAT', 'CASES', 'REGISTRY', 'TOOLS', 'KNOWLEDGE', 'FILES', 'DOCUMENTS', 'MODELS'].map((s) => `NEXT_PUBLIC_OPS_${s}_API_URL`),
  'NEXT_PUBLIC_OPS_EMBED_URL',
];
const standIns = Object.fromEntries(ADDRESSES.map((name) => [name, placeholder(name)]));
const CHAT = { NEXT_PUBLIC_OPS_CHAT_API_URL: 'http://127.0.0.1:4001' };

/**
 * Stands in for `pnpm exec next build` and the SDK's `pnpm run build`: records the call; the SDK's dist is its source, and
 * the console's build is the NEXT_PUBLIC values it was given and the dist it found.
 */
const FAKE_PNPM = `#!${process.execPath}
const { appendFileSync, copyFileSync, existsSync, mkdirSync, writeFileSync } = require('node:fs');
appendFileSync(process.env.CALLS, process.argv.slice(2).join(' ') + '\\n');
if (process.argv[2] === 'run') {
  mkdirSync('dist', { recursive: true });
  copyFileSync('src/client.ts', 'dist/index.js');
  process.exit(0);
}
mkdirSync(process.env.OPS_CONSOLE_DIST_DIR, { recursive: true });
const given = Object.entries(process.env).filter(([name]) => name.startsWith('NEXT_PUBLIC_'));
writeFileSync(process.env.OPS_CONSOLE_DIST_DIR + '/values.json', JSON.stringify(Object.fromEntries(given)));
const sdk = '../../sdk/typescript/dist/index.js';
if (existsSync(sdk)) copyFileSync(sdk, process.env.OPS_CONSOLE_DIST_DIR + '/sdk.js');
`;

function fakeConsole() {
  const root = mkdtempSync(join(tmpdir(), 'build-root-'));
  const appDir = join(root, 'apps/console');
  const bin = join(root, 'bin');
  const calls = join(root, 'calls');
  mkdirSync(appDir, { recursive: true });
  mkdirSync(bin);
  writeFileSync(join(appDir, 'tsconfig.json'), '{}');
  writeFileSync(join(bin, 'pnpm'), FAKE_PNPM, { mode: 0o755 });
  return {
    root,
    build: (publicEnv: Record<string, string>) => ensureConsoleBuild(root, publicEnv, { PATH: bin, CALLS: calls }, join(root, 'logs')),
    calls: () => readFileSync(calls, 'utf8').trim().split('\n'),
    values: (dist: string) => JSON.parse(readFileSync(join(appDir, dist, 'values.json'), 'utf8')) as Record<string, string>,
    remove: () => rmSync(root, { recursive: true, force: true }),
  };
}

test('runs with different service addresses share one console build, which carries a stand-in for every address', async () => {
  const app = fakeConsole();
  const few = await app.build(CHAT);
  const more = await app.build({ ...CHAT, NEXT_PUBLIC_OPS_TOOLS_API_URL: 'http://127.0.0.1:4002', NEXT_PUBLIC_OPS_MODELS_API_URL: 'http://127.0.0.1:4003' });
  assert.deepEqual(app.calls(), ['exec next build']);
  assert.equal(more.dist, few.dist);
  assert.deepEqual(app.values(few.dist), standIns);
  assert.deepEqual(few.placeholders, standIns);
  app.remove();
});

test('a console setting that is not a service address gets its own build, made with its value', async () => {
  const app = fakeConsole();
  const plain = await app.build(CHAT);
  const switched = await app.build({ ...CHAT, NEXT_PUBLIC_OPS_CACHE: 'off' });
  assert.notEqual(switched.dist, plain.dist);
  assert.equal(app.values(switched.dist).NEXT_PUBLIC_OPS_CACHE, 'off');
  app.remove();
});

test("a run's copy of the build holds its own addresses and an empty one for each service it does not have", async () => {
  const app = fakeConsole();
  materializeConsoleBuild(app.root, await app.build(CHAT), '.next-run', CHAT);
  assert.deepEqual(app.values('.next-run'), { ...Object.fromEntries(ADDRESSES.map((name) => [name, ''])), ...CHAT });
  app.remove();
});

/** A console whose TypeScript SDK has `files`, each holding '1'. */
function withSdk(files: string[]) {
  const app = fakeConsole();
  const sdk = join(app.root, 'sdk/typescript');
  for (const folder of ['src/generated', 'test', 'dist']) mkdirSync(join(sdk, folder), { recursive: true });
  for (const file of [...files, 'dist/index.js']) writeFileSync(join(sdk, file), '1');
  return { ...app, sdk, builtFrom: (dist: string) => readFileSync(join(app.root, 'apps/console', dist, 'sdk.js'), 'utf8') };
}

test('a change in the TypeScript SDK makes a new console build that holds the change, whatever its files\' dates', async () => {
  const files = ['src/client.ts', 'src/generated/agents.ts', 'package.json', 'tsconfig.json'];
  const app = withSdk(files);
  const builds = [(await app.build(CHAT)).dist];
  assert.equal(app.builtFrom(builds[0]!), '1');
  for (const file of files) {
    writeFileSync(join(app.sdk, file), '2');
    // Older than the dist, as a synced checkout's files are.
    utimesSync(join(app.sdk, file), 1, 1);
    builds.push((await app.build(CHAT)).dist);
    assert.equal(app.builtFrom(builds.at(-1)!), '2', file);
  }
  assert.equal(new Set(builds).size, files.length + 1, builds.join(' '));
  writeFileSync(join(app.sdk, 'test/client.test.mjs'), '2');
  assert.equal((await app.build(CHAT)).dist, builds.at(-1), 'a file the build does not read keeps the build');
  app.remove();
});

test('two console builds at one moment never write the SDK while the other reads it', async () => {
  const app = withSdk(['src/client.ts']);
  await Promise.all([app.build(CHAT), app.build({ ...CHAT, NEXT_PUBLIC_OPS_CACHE: 'off' })]);
  assert.deepEqual(app.calls(), ['run build', 'exec next build', 'run build', 'exec next build']);
  app.remove();
});
