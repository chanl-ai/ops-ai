/**
 * The saved sign-in the Python SDK and `opsai` read: `~/.config/ops-ai/config.json`, or $OPS_CONFIG, holding named
 * profiles. Node only; a browser has no such file and gets nothing from here.
 *
 * Programs sharing the file take turns on `<saved file>.lock`, created exclusively, and a finished file is moved into
 * place. The Python SDK (sdk/python/src/ops_ai/_saved_file.py) takes the same lock the same way: change them together.
 */
import type { Config, SavedSignIn } from './transport.js';

interface SavedProfile {
  baseUrl?: string;
  apiKey?: string;
  accessToken?: string;
  refreshToken?: string;
  team?: string;
  services?: Config['services'];
  anonymous?: boolean;
}
interface SavedFile {
  current?: string;
  profiles?: Record<string, SavedProfile>;
}
const LOCK_STALE_MS = 30_000; // a lock this old was left by a dead program; the same as LOCK_STALE_S in _saved_file.py
const LOCK_WAIT_MS = 45_000; // longer than LOCK_STALE_MS, so a waiter outlasts a dead holder; LOCK_WAIT_S there
const LOCK_POLL_MS = 50;

// Only the parts used, so the SDK builds without @types/node.
interface NodeModules {
  fs: {
    existsSync(path: string): boolean;
    readFileSync(path: string, encoding: 'utf8'): string;
    writeFileSync(fd: number, data: string): void;
    openSync(path: string, flags: 'wx', mode: number): number;
    fsyncSync(fd: number): void;
    closeSync(fd: number): void;
    renameSync(from: string, to: string): void;
    unlinkSync(path: string): void;
    statSync(path: string): { mtimeMs: number };
    lstatSync(path: string): { isSymbolicLink(): boolean };
    realpathSync(path: string): string;
  };
  path: { join(...parts: string[]): string };
  os: { homedir(): string };
}
type NodeProcess = {
  env: Record<string, string | undefined>;
  getBuiltinModule?: (id: string) => unknown;
};

function node(): { env: NodeProcess['env']; m: NodeModules } | undefined {
  const proc = (globalThis as { process?: NodeProcess }).process;
  const get = proc?.getBuiltinModule?.bind(proc);
  if (!proc || !get) return undefined;
  return { env: proc.env, m: { fs: get('node:fs'), path: get('node:path'), os: get('node:os') } as NodeModules };
}

function configPath(n: NonNullable<ReturnType<typeof node>>): string {
  if (n.env.OPS_CONFIG) return n.env.OPS_CONFIG;
  const base = n.env.XDG_CONFIG_HOME || n.m.path.join(n.m.os.homedir(), '.config');
  return n.m.path.join(base, 'ops-ai', 'config.json');
}

type Fs = NodeModules['fs'];

const errorCode = (e: unknown) => (e as { code?: string }).code;

function unlessMissing<T>(act: () => T): T | undefined {
  try {
    return act();
  } catch (e) {
    if (errorCode(e) === 'ENOENT') return undefined;
    throw e;
  }
}

/** The file itself when `file` is a link to it, so a move replaces the file and leaves the link. */
function realPath(fs: Fs, file: string): string {
  return unlessMissing(() => fs.lstatSync(file).isSymbolicLink()) ? fs.realpathSync(file) : file;
}

/** Makes `path` holding `text`, readable by its owner only from the start; false when it is already there. */
function create(fs: Fs, path: string, text: string): boolean {
  let fd: number;
  try {
    fd = fs.openSync(path, 'wx', 0o600);
  } catch (e) {
    const windows = (globalThis as { process?: { platform?: string } }).process?.platform === 'win32';
    // Windows answers EPERM for a file another program is in the middle of removing.
    if (errorCode(e) === 'EEXIST' || (windows && errorCode(e) === 'EPERM')) return false;
    throw e;
  }
  try {
    fs.writeFileSync(fd, text);
    fs.fsyncSync(fd);
  } catch (e) {
    fs.closeSync(fd);
    fs.unlinkSync(path);
    throw e;
  }
  fs.closeSync(fd);
  return true;
}

function stale(fs: Fs, path: string): boolean {
  const made = unlessMissing(() => fs.statSync(path).mtimeMs);
  return made !== undefined && Date.now() - made > LOCK_STALE_MS;
}

/** Removes a stale lock while holding `<lock>.takeover`: two waiters that both saw it stale must not have the second
 * remove the lock the first has just made. */
function removeStale(fs: Fs, lock: string): void {
  const guard = `${lock}.takeover`;
  if (create(fs, guard, 'takeover')) {
    try {
      if (stale(fs, lock)) unlessMissing(() => fs.unlinkSync(lock));
    } finally {
      unlessMissing(() => fs.unlinkSync(guard));
    }
  } else if (stale(fs, guard)) {
    unlessMissing(() => fs.unlinkSync(guard));
  }
}

/** Takes the lock beside `file`; the answer releases it. */
async function lockFile(fs: Fs, file: string): Promise<() => void> {
  const lock = `${realPath(fs, file)}.lock`;
  const mark = globalThis.crypto.randomUUID();
  const deadline = Date.now() + LOCK_WAIT_MS;
  while (!create(fs, lock, mark)) {
    if (stale(fs, lock)) removeStale(fs, lock);
    if (Date.now() > deadline) {
      throw new Error(
        `Another program still holds ${lock} after ${LOCK_WAIT_MS / 1000} seconds. ` +
          'If none is using this sign-in, delete that file.',
      );
    }
    await new Promise((r) => setTimeout(r, LOCK_POLL_MS));
  }
  // Only our own: a program stalled past LOCK_STALE_MS finds another's lock here.
  return () => {
    if (unlessMissing(() => fs.readFileSync(lock, 'utf8')) === mark) unlessMissing(() => fs.unlinkSync(lock));
  };
}

/** Replaces `file` with `text` in one move; a write that stops part way leaves it as it was. */
function writePrivate(fs: Fs, file: string, text: string): void {
  const path = realPath(fs, file);
  const tmp = `${path}.${globalThis.crypto.randomUUID()}.tmp`;
  try {
    create(fs, tmp, text);
    fs.renameSync(tmp, path);
  } finally {
    unlessMissing(() => fs.unlinkSync(tmp));
  }
}

function readSaved(fs: Fs, file: string): SavedFile {
  const text = fs.readFileSync(file, 'utf8');
  try {
    return JSON.parse(text) as SavedFile;
  } catch {
    // Not the parser's error: it quotes the file, tokens included.
    throw new Error(`${file} is not valid JSON: fix or remove it, then run \`opsai login\`.`);
  }
}

/** Only a profile the file holds as its own key: a name such as __proto__ never reaches Object.prototype. */
function ownProfile(saved: SavedFile, name: string): SavedProfile | undefined {
  const profiles = saved.profiles ?? {};
  return Object.prototype.hasOwnProperty.call(profiles, name) ? profiles[name] : undefined;
}

/** Where a profile points: a pair saved for another address is never sent to this one. */
const address = (p: SavedProfile) => JSON.stringify([p.baseUrl, p.services]);

/** The named profile (else the file's current one, else `default`) as client options. Only the login file is read: its
 * location may come from $OPS_CONFIG or $XDG_CONFIG_HOME, but no credential, address or profile name comes from the
 * environment. */
export function savedOptions(name?: string): Partial<Config> & { anonymous?: true; found?: true } {
  const n = node();
  if (!n) return {};
  const file = configPath(n);
  if (!n.m.fs.existsSync(file)) return {};
  const saved = readSaved(n.m.fs, file);
  const chosen = name ?? saved.current ?? 'default';
  const p = saved.profiles?.[chosen];
  if (!p) return {};
  // `found` says the file has this profile at all, even an empty one: its error names a different fix from a missing one.
  const out: Partial<Config> & { anonymous?: true; found?: true } = {
    baseUrl: p.baseUrl, apiKey: p.apiKey, team: p.team, services: p.services, found: true,
  };
  // A profile that holds no credential and says so: a dev-auth stack names the person by the team header alone.
  if (p.anonymous === true && !(p.apiKey || p.accessToken)) out.anonymous = true;
  // A saved person's token, renewed on a 401 with its refresh token and written back, as in the Python SDK.
  if (p.accessToken) {
    out.accessToken = p.accessToken;
    if (p.refreshToken) {
      const fs = n.m.fs;
      const source: SavedSignIn = {
        seen: [p.accessToken, p.refreshToken],
        lock: () => lockFile(fs, file),
        read: () => {
          const held = unlessMissing(() => ownProfile(readSaved(fs, file), chosen));
          if (!held?.accessToken || !held.refreshToken || address(held) !== address(p)) return undefined;
          return [held.accessToken, held.refreshToken];
        },
      };
      out.session = {
        accessToken: p.accessToken,
        refreshToken: p.refreshToken,
        saved: source,
        onRenew: (accessToken, refreshToken) => {
          const fresh = readSaved(fs, file);
          const held = ownProfile(fresh, chosen);
          if (!held) return;
          held.accessToken = accessToken;
          held.refreshToken = refreshToken;
          writePrivate(fs, file, JSON.stringify(fresh, null, 2));
          source.seen = [accessToken, refreshToken];
        },
      };
    }
  }
  return out;
}
