/**
 * The saved sign-in the Python SDK and `opsai` read: `~/.config/ops-ai/config.json`, or $OPS_CONFIG, holding named
 * profiles. Node only; a browser has no such file and gets nothing from here.
 */
import type { Config } from './transport.js';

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
// Only the parts used, so the SDK builds without @types/node.
interface NodeModules {
  fs: {
    existsSync(path: string): boolean;
    readFileSync(path: string, encoding: 'utf8'): string;
    writeFileSync(path: string, data: string, options: { mode: number }): void;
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

/** The named profile (else the file's current one, else `default`) as client options. Only the login file is read: its
 * location may come from $OPS_CONFIG or $XDG_CONFIG_HOME, but no credential, address or profile name comes from the
 * environment. */
export function savedOptions(name?: string): Partial<Config> & { anonymous?: true; found?: true } {
  const n = node();
  if (!n) return {};
  const file = configPath(n);
  if (!n.m.fs.existsSync(file)) return {};
  const saved = JSON.parse(n.m.fs.readFileSync(file, 'utf8')) as SavedFile;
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
      out.session = {
        accessToken: p.accessToken,
        refreshToken: p.refreshToken,
        onRenew: (accessToken, refreshToken) => {
          const fresh = JSON.parse(n.m.fs.readFileSync(file, 'utf8')) as SavedFile;
          // Only a profile the file already holds as its own key: a name such as __proto__ never reaches Object.prototype.
          const profiles = fresh.profiles ?? {};
          if (!Object.prototype.hasOwnProperty.call(profiles, chosen)) return;
          const held = profiles[chosen];
          if (!held) return;
          held.accessToken = accessToken;
          held.refreshToken = refreshToken;
          n.m.fs.writeFileSync(file, JSON.stringify(fresh, null, 2), { mode: 0o600 });
        },
      };
    }
  }
  return out;
}
