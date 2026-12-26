/**
 * The saved sign-in the Python SDK and `opsai` read: `~/.config/ops-ai/config.json`, or $OPS_CONFIG, holding named
 * profiles. Node only; a browser has no such file and gets nothing from here.
 *
 * Programs sharing the file take turns on `<saved file>.lock`, created exclusively, and a finished file is moved into
 * place. Where the folder or the file allows neither (a folder that takes no new file, one file mounted on its own), the
 * file is written in place instead. A refresh token is `<session id>.<secret>`, so another session's pair in the file is
 * a new sign-in, taken only if it is the same person's. The Python SDK (sdk/python/src/ops_ai/_saved_file.py and
 * _config.py) does the same the same way: change them together.
 */
import { Unauthorized } from './errors.js';
import type { Config, SavedSignIn } from './transport.js';

interface SavedProfile {
  baseUrl?: string;
  apiKey?: string;
  accessToken?: string;
  refreshToken?: string;
  team?: string;
  /** Who `opsai login` signed in. */
  personId?: string | null;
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
// What a folder that takes no new file answers, and what a move onto a file that cannot be moved over answers.
const NO_NEW_FILE = ['EACCES', 'EPERM', 'EROFS'];
const NO_MOVE = [...NO_NEW_FILE, 'EBUSY'];
// The names both SDKs give the file they move into place: 16 hex digits in _saved_file.py, a UUID here.
const LEFTOVER = /^\.(?:[0-9a-f]{16}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.tmp$/;

// Only the parts used, so the SDK builds without @types/node.
interface NodeModules {
  fs: {
    existsSync(path: string): boolean;
    readFileSync(path: string, encoding: 'utf8'): string;
    writeFileSync(fd: number, data: string): void;
    openSync(path: string, flags: 'wx' | 'r+', mode?: number): number;
    ftruncateSync(fd: number, length: number): void;
    chmodSync(path: string, mode: number): void;
    readdirSync(path: string): string[];
    fsyncSync(fd: number): void;
    closeSync(fd: number): void;
    renameSync(from: string, to: string): void;
    unlinkSync(path: string): void;
    statSync(path: string): { mtimeMs: number };
    lstatSync(path: string): { isSymbolicLink(): boolean };
    realpathSync(path: string): string;
  };
  path: { join(...parts: string[]): string; dirname(path: string): string; basename(path: string): string };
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

interface Lock {
  /** Whether the lock is still this holder's: one stalled past LOCK_STALE_MS may have had it taken over. */
  held(): boolean;
  release(): void;
}

/** Takes the lock beside `file`. A saved file in a folder where no lock can be made is used without one. */
async function lockFile(fs: Fs, file: string): Promise<Lock> {
  const lock = `${realPath(fs, file)}.lock`;
  const mark = globalThis.crypto.randomUUID();
  const deadline = Date.now() + LOCK_WAIT_MS;
  const take = (): boolean => {
    if (create(fs, lock, mark)) return true;
    if (stale(fs, lock)) removeStale(fs, lock);
    return false;
  };
  try {
    while (!take()) {
      if (Date.now() > deadline) {
        throw new Error(
          `Another program still holds ${lock} after ${LOCK_WAIT_MS / 1000} seconds. ` +
            'If none is using this sign-in, delete that file.',
        );
      }
      await new Promise((r) => setTimeout(r, LOCK_POLL_MS));
    }
  } catch (e) {
    if (!NO_NEW_FILE.includes(errorCode(e) ?? '') || !fs.existsSync(file)) throw e;
    return { held: () => true, release: () => {} };
  }
  const held = () => unlessMissing(() => fs.readFileSync(lock, 'utf8')) === mark;
  // Only our own: a program stalled past LOCK_STALE_MS finds another's lock here.
  return {
    held,
    release: () => {
      if (held()) unlessMissing(() => fs.unlinkSync(lock));
    },
  };
}

const attempt = (act: () => void): void => {
  try {
    act();
  } catch {
    // Tidying only: a failure here changes nothing the caller relies on.
  }
};

/** Removes the files a program killed between writing and moving left beside `path`; each holds tokens. The caller holds
 * the lock, so none of them is still being written. */
function removeLeftovers(m: NodeModules, path: string): void {
  const name = m.path.basename(path);
  const folder = m.path.dirname(path);
  attempt(() => {
    for (const other of m.fs.readdirSync(folder)) {
      if (other.startsWith(name) && LEFTOVER.test(other.slice(name.length))) {
        attempt(() => m.fs.unlinkSync(m.path.join(folder, other)));
      }
    }
  });
}

/** Only where no file can be moved over `path`: a write cut short here can leave it broken. */
function writeInPlace(fs: Fs, path: string, text: string): void {
  const fd = fs.openSync(path, 'r+');
  try {
    fs.writeFileSync(fd, text);
    fs.ftruncateSync(fd, new TextEncoder().encode(text).length);
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  // After the write, so a file made read-only is left as it is; one another user owns keeps its mode.
  attempt(() => fs.chmodSync(path, 0o600));
}

/** Replaces `file` with `text` in one move; a write that stops part way leaves it as it was. Where no file can be made
 * beside it or moved over it, writes it in place. */
function writePrivate(m: NodeModules, file: string, text: string): void {
  const { fs } = m;
  const path = realPath(fs, file);
  removeLeftovers(m, path);
  const tmp = `${path}.${globalThis.crypto.randomUUID()}.tmp`;
  try {
    create(fs, tmp, text);
    fs.renameSync(tmp, path);
  } catch (e) {
    if (!NO_MOVE.includes(errorCode(e) ?? '') || !fs.existsSync(path)) throw e;
    writeInPlace(fs, path, text);
  } finally {
    attempt(() => fs.unlinkSync(tmp));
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

const sessionId = (refreshToken: string): string | undefined =>
  refreshToken.includes('.') ? refreshToken.slice(0, refreshToken.indexOf('.')) : undefined;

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
      let lock: Lock | undefined;
      const source: SavedSignIn = {
        seen: [p.accessToken, p.refreshToken],
        lock: async () => {
          lock = await lockFile(fs, file);
          return lock.release;
        },
        read: () => {
          const held = unlessMissing(() => ownProfile(readSaved(fs, file), chosen));
          if (!held?.accessToken || !held.refreshToken || address(held) !== address(p)) return undefined;
          const [before, now] = [sessionId(source.seen[1]), sessionId(held.refreshToken)];
          // Another sign-in, and not known to be the same person's: a file that does not say who (an older opsai
          // wrote it) cannot show that, so the program stops rather than go on as whoever signed in.
          if (before !== now && !(p.personId && held.personId === p.personId)) {
            throw new Unauthorized(
              401,
              'sign_in_changed',
              `Profile ${chosen} is now signed in as someone else, so this program stopped: start it again to act as them.`,
            );
          }
          return [held.accessToken, held.refreshToken];
        },
        checkCanKeep: () => {
          try {
            writePrivate(n.m, file, fs.readFileSync(file, 'utf8'));
          } catch {
            throw new Error(
              `The sign-in was not renewed because ${file} cannot be saved: make that file or its folder writable, then try again.`,
            );
          }
        },
      };
      out.session = {
        accessToken: p.accessToken,
        refreshToken: p.refreshToken,
        saved: source,
        onRenew: (accessToken, refreshToken) => {
          // Another program has taken the lock over since: what it saved stays.
          if (!lock?.held()) return;
          const fresh = readSaved(fs, file);
          const held = ownProfile(fresh, chosen);
          if (!held) return;
          held.accessToken = accessToken;
          held.refreshToken = refreshToken;
          writePrivate(n.m, file, JSON.stringify(fresh, null, 2));
          source.seen = [accessToken, refreshToken];
        },
      };
    }
  }
  return out;
}
