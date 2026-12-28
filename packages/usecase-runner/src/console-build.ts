// The console a use case drives, served from a production build instead of `next dev`.
//
// `next dev` costs several GB per run and compiles each page on its first hit, so every isolated run paid for a full
// compile. Here the console is built once per source hash and per set of console switches, cached under
// node_modules/.cache, and each run copies that build and starts `next start` on it.
//
// NEXT_PUBLIC_* values are written into the build, and a run's service ports differ every time. The build is made with a
// placeholder for every service URL (CONSOLE_URLS), and the run's copy has each replaced by that run's URL, or by an
// empty string for a service the run does not start; the console reads an empty address as one that is not set
// (apps/console/src/lib/api/address.ts). So runs with different services share one build. Every other NEXT_PUBLIC_*
// value (the sign-in adapter, a switch) is built in and is part of the cache key.
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const MARKER = '.ops-build-complete';
/** The TypeScript SDK's folder, from the repository's root. */
const SDK = 'sdk/typescript';
/** Variables whose value is the run's own address; every other NEXT_PUBLIC value (the sign-in adapter's name) is kept as given. */
export const isUrl = (name: string) => name.endsWith('_URL');
/** The addresses a deployed console needs, one per service; the console image refuses to start without one. */
export const SERVICE_URLS: readonly string[] = [
  'NEXT_PUBLIC_OPS_PLATFORM_API_URL',
  'NEXT_PUBLIC_OPS_CHAT_API_URL',
  'NEXT_PUBLIC_OPS_CASES_API_URL',
  'NEXT_PUBLIC_OPS_REGISTRY_API_URL',
  'NEXT_PUBLIC_OPS_TOOLS_API_URL',
  'NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL',
  'NEXT_PUBLIC_OPS_FILES_API_URL',
  'NEXT_PUBLIC_OPS_DOCUMENTS_API_URL',
  'NEXT_PUBLIC_OPS_MODELS_API_URL',
];
/** Every address a use case's build carries a placeholder for: the services' and the embed app's. */
export const CONSOLE_URLS: readonly string[] = [...SERVICE_URLS, 'NEXT_PUBLIC_OPS_EMBED_URL'];
/** The stand-in a build carries for one URL; the console image swaps it at start too (deploy/images/console-start.mjs). */
export const placeholder = (name: string) => `http://ph-${name.toLowerCase().replace(/[^a-z]+/g, '-')}.invalid`;

function hashDir(dir: string, into: ReturnType<typeof createHash>): void {
  for (const name of readdirSync(dir).sort()) {
    const p = join(dir, name);
    const s = statSync(p);
    if (s.isDirectory()) hashDir(p, into);
    else into.update(`${p}\0`).update(readFileSync(p));
  }
}

/**
 * The key of a build: the console's sources and config, What's new and Coming next (the repo's changelog/ and
 * roadmap.json, which next.config.ts reads into the build), the TypeScript SDK's sources, the Next version and the
 * NEXT_PUBLIC_* values built in. A clean tree hashes the same as its commit.
 */
export function buildKey(appDir: string, shape: Record<string, string>): string {
  const h = createHash('sha1');
  for (const part of ['src', 'public']) if (existsSync(join(appDir, part))) hashDir(join(appDir, part), h);
  for (const f of ['next.config.ts', 'package.json', 'postcss.config.mjs', 'tsconfig.json', 'components.json']) if (existsSync(join(appDir, f))) h.update(readFileSync(join(appDir, f)));
  const repoRoot = join(appDir, '..', '..');
  if (existsSync(join(repoRoot, 'changelog'))) hashDir(join(repoRoot, 'changelog'), h);
  if (existsSync(join(repoRoot, 'roadmap.json'))) h.update(readFileSync(join(repoRoot, 'roadmap.json')));
  const sdk = join(repoRoot, SDK);
  if (existsSync(join(sdk, 'src'))) hashDir(join(sdk, 'src'), h);
  for (const f of ['package.json', 'tsconfig.json']) if (existsSync(join(sdk, f))) h.update(readFileSync(join(sdk, f)));
  h.update(JSON.stringify(shape));
  return h.digest('hex').slice(0, 12);
}

function run(argv: string[], cwd: string, env: NodeJS.ProcessEnv, logFile: string): Promise<void> {
  const log = openSync(logFile, 'a');
  return new Promise((done, fail) => {
    const child = spawn(argv[0]!, argv.slice(1), { cwd, env, stdio: ['ignore', log, log] });
    child.on('error', fail);
    child.on('close', (code) => (code === 0 ? done() : fail(new Error(`${argv.join(' ')} exited with ${code}; see ${logFile}`))));
  });
}

/**
 * The cached build for this source and these switches, made if there is none. `publicEnv` is the NEXT_PUBLIC_* set the
 * run would give `next dev`; the addresses it leaves out get a placeholder too. Returns the build's directory name
 * (under apps/console) and the placeholder for each URL.
 */
export async function ensureConsoleBuild(root: string, publicEnv: Record<string, string>, baseEnv: NodeJS.ProcessEnv, logDir: string): Promise<{ dist: string; placeholders: Record<string, string> }> {
  const appDir = join(root, 'apps/console');
  const placeholders: Record<string, string> = Object.fromEntries(CONSOLE_URLS.map((name) => [name, placeholder(name)]));
  const shape: Record<string, string> = { ...placeholders };
  for (const [k, v] of Object.entries(publicEnv)) {
    shape[k] = isUrl(k) ? placeholder(k) : v;
    if (isUrl(k)) placeholders[k] = placeholder(k);
  }
  const key = buildKey(appDir, shape);
  const dist = `node_modules/.cache/console-build-${key}`;
  const dir = join(appDir, dist);
  // One lock for every key: each build writes the checkout's one SDK dist, which another's `next build` would be reading.
  const lock = join(appDir, 'node_modules/.cache/console-build-checkout.lock');
  mkdirSync(join(appDir, 'node_modules/.cache'), { recursive: true });
  // One run builds; a run that starts meanwhile waits for it rather than building the same thing twice.
  for (let waited = 0; !existsSync(join(dir, MARKER)); waited += 1) {
    if (!claimLock(lock)) {
      if (waited > 900) throw new Error(`console build ${key} did not finish in 15 minutes (lock ${lock})`);
      await new Promise((r) => setTimeout(r, 1000));
      continue;
    }
    const stopHolding = holdLock(lock);
    try {
      if (!existsSync(join(dir, MARKER))) {
        rmSync(dir, { recursive: true, force: true });
        const env: NodeJS.ProcessEnv = { ...baseEnv };
        for (const k of Object.keys(env)) if (k.startsWith('NEXT_PUBLIC_')) delete env[k];
        Object.assign(env, shape, { OPS_CONSOLE_DIST_DIR: dist, OPS_CONSOLE_TSCONFIG: `node_modules/.cache/tsconfig-build-${key}.json`, OPS_CONSOLE_SKIP_TYPECHECK: '1', NODE_ENV: 'production' });
        writeFileSync(join(appDir, env.OPS_CONSOLE_TSCONFIG!), `${JSON.stringify({ extends: '../../tsconfig.json', include: (JSON.parse(readFileSync(join(appDir, 'tsconfig.json'), 'utf8')) as { include?: string[] }).include?.map((p) => `../../${p}`) ?? [] }, null, 2)}\n`);
        mkdirSync(logDir, { recursive: true });
        const log = join(logDir, `console-build-${key}.log`);
        // The console imports the SDK's dist, which git ignores. It is built here whatever its files' dates say: an older
        // one would be kept under the new sources' key.
        if (existsSync(join(root, SDK, 'src'))) await run(['pnpm', 'run', 'build'], join(root, SDK), baseEnv, log);
        await run(['pnpm', 'exec', 'next', 'build'], appDir, env, log);
        writeFileSync(join(dir, MARKER), `${new Date().toISOString()}\n`);
        pruneOld(join(appDir, 'node_modules/.cache'), dist);
      }
    } catch (e) {
      // The folder is this run's only while this run still holds the lock: a builder that took the lock over is writing
      // into the same folder, and deleting it fails that build too.
      if (lockOwner(lock) === process.pid) rmSync(dir, { recursive: true, force: true });
      throw e;
    } finally {
      stopHolding();
      if (lockOwner(lock) === process.pid) rmSync(lock, { recursive: true, force: true });
    }
  }
  return { dist, placeholders };
}

/** A lock that names no owner and is untouched this long is abandoned; a lock that names one is judged by whether the process lives. */
const STALE_LOCK_MS = 30_000;
const LOCK_BEAT_MS = 5_000;
/** Takeover markers older than this are removed by `pruneOld`. */
const LOCK_LEFTOVER_MS = 3_600_000;

/** Whether a process exists; EPERM means it runs under another user. */
export function processAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return (e as NodeJS.ErrnoException).code === 'EPERM';
  }
}

/**
 * Takes the build lock, a directory holding its owner's pid. A dropped box connection kills a build mid-way, and its
 * lock would otherwise make every later ui run wait 15 minutes and fail, so a lock whose owner's process is gone is
 * taken over at once, however fresh it is. A lock whose owner lives is never taken over, however long since its last
 * beat: a build can outlast any window, and a second builder in the same folder fails both. A lock that names no owner
 * (its maker stopped between making the folder and writing the pid) is taken over once `STALE_LOCK_MS` has passed.
 *
 * The takeover is claimed per abandoned lock: the waiter that creates `<lock>.stale-<inode>-<mtime>` alone may remove
 * that lock, and the marker is kept rather than cleared. A second waiter that judged the same lock abandoned finds the
 * marker there and stops, and a fresh lock has another inode and mtime, so no waiter can remove the lock that replaced
 * the abandoned one. `pruneOld` removes markers after an hour.
 */
export function claimLock(lock: string, now: number = Date.now()): boolean {
  if (!tryMkdir(lock)) {
    const seen = statOrUndefined(lock);
    if (!seen) return false;
    const owner = lockOwner(lock);
    const abandoned = owner === undefined ? now - seen.mtimeMs > STALE_LOCK_MS : !processAlive(owner);
    if (!abandoned) return false;
    if (!tryMkdir(`${lock}.stale-${seen.ino}-${Math.trunc(seen.mtimeMs)}`)) return false;
    rmSync(lock, { recursive: true, force: true });
    // A run that starts now may make the lock first; then it holds it and this one waits.
    if (!tryMkdir(lock)) return false;
  }
  // Written aside and renamed in, so the release check never reads a half-written owner.
  const tmp = join(lock, `owner.${process.pid}`);
  writeFileSync(tmp, `${process.pid}\n`);
  renameSync(tmp, join(lock, 'owner'));
  return true;
}

function tryMkdir(path: string): boolean {
  try {
    mkdirSync(path);
    return true;
  } catch {
    return false;
  }
}

function statOrUndefined(path: string): { ino: number; mtimeMs: number } | undefined {
  try {
    return statSync(path);
  } catch {
    return undefined;
  }
}

/** Keeps a held lock fresh while the build runs; returns the stop. */
function holdLock(lock: string): () => void {
  const beat = setInterval(() => {
    try {
      const t = new Date();
      utimesSync(lock, t, t);
    } catch {
      // released or taken: the release check below sees it
    }
  }, LOCK_BEAT_MS);
  beat.unref();
  return () => clearInterval(beat);
}

function lockOwner(lock: string): number | undefined {
  try {
    const text = readFileSync(join(lock, 'owner'), 'utf8').trim();
    return /^\d+$/.test(text) && Number(text) > 0 ? Number(text) : undefined;
  } catch {
    return undefined;
  }
}

/** Newest builds kept besides the current one: a build is some hundred MB and a new source hash makes another. */
const KEEP_BUILDS = 3;
/** A build older than this goes even when it is among the newest. */
const BUILD_MAX_AGE_MS = 86_400_000;

/**
 * Old builds go, with the tsconfig each wrote beside it. A build is kept while it is the current one, or one of the
 * `KEEP_BUILDS` newest and under a day old. A three-day age alone kept every source hash of three days: 300 builds,
 * over a hundred GB.
 */
export function pruneOld(cacheDir: string, keep: string, now: number = Date.now()): string[] {
  const builds: { name: string; mtimeMs: number }[] = [];
  for (const name of readdirSync(cacheDir)) {
    if (!name.startsWith('console-build-') || `node_modules/.cache/${name}` === keep) continue;
    if (name.includes('.lock')) {
      // A takeover marker: an hour is far past the few milliseconds a takeover needs.
      const left = /\.lock\.stale-/.test(name) ? statOrUndefined(join(cacheDir, name)) : undefined;
      if (left && now - left.mtimeMs > LOCK_LEFTOVER_MS) rmSync(join(cacheDir, name), { recursive: true, force: true });
      continue;
    }
    try {
      builds.push({ name, mtimeMs: statSync(join(cacheDir, name)).mtimeMs });
    } catch {
      // another run is removing it
    }
  }
  builds.sort((a, b) => b.mtimeMs - a.mtimeMs);
  const removed: string[] = [];
  builds.forEach(({ name, mtimeMs }, i) => {
    if (i < KEEP_BUILDS && now - mtimeMs < BUILD_MAX_AGE_MS) return;
    rmSync(join(cacheDir, name), { recursive: true, force: true });
    rmSync(join(cacheDir, `tsconfig-build-${name.slice('console-build-'.length)}.json`), { force: true });
    removed.push(name);
  });
  return removed;
}

function* files(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    if (name === 'cache') continue;
    const p = join(dir, name);
    const s = statSync(p);
    if (s.isDirectory()) yield* files(p);
    else if (s.size < 8_000_000) yield p;
  }
}

/**
 * This run's copy of a cached build: every placeholder becomes the run's URL, and the build's directory name (which
 * `required-server-files.json` records) becomes the copy's.
 */
export function materializeConsoleBuild(root: string, build: { dist: string; placeholders: Record<string, string> }, runDist: string, urls: Record<string, string>): void {
  const appDir = join(root, 'apps/console');
  const from = join(appDir, build.dist);
  const to = join(appDir, runDist);
  rmSync(to, { recursive: true, force: true });
  cpSync(from, to, { recursive: true });
  // Touch the cached build so pruning counts it as used.
  writeFileSync(join(from, MARKER), `${new Date().toISOString()}\n`);
  const swaps: [Buffer, Buffer][] = [[Buffer.from(build.dist), Buffer.from(runDist)]];
  for (const [name, ph] of Object.entries(build.placeholders)) swaps.push([Buffer.from(ph), Buffer.from(urls[name] ?? '')]);
  for (const f of files(to)) {
    let buf = readFileSync(f);
    let changed = false;
    for (const [a, b] of swaps) {
      if (!buf.includes(a)) continue;
      const parts: Buffer[] = [];
      let at = 0;
      for (let i = buf.indexOf(a, at); i !== -1; i = buf.indexOf(a, at)) {
        parts.push(buf.subarray(at, i), b);
        at = i + a.length;
      }
      parts.push(buf.subarray(at));
      buf = Buffer.concat(parts);
      changed = true;
    }
    if (changed) writeFileSync(f, buf);
  }
}
