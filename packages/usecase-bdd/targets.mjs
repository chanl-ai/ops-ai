// Which stack a URL is, and so whose sign-ins a run may use there. Only three kinds are known: this machine (a local
// stack or a branch preview, signed in as the dev seed's people), the staging app (its role accounts), and a host with
// a users file naming its accounts (a box or any other install). Anything else is refused before a sign-in is sent.
// A users-file host meets the same rules as packages/usecase-runner/src/deployed.ts hostRefusal: an https origin and
// nothing more, and a name that does not say production.
import { spawnSync } from 'node:child_process';

/** The users file a host other than this machine and staging needs: each persona's email, team and password variable. */
export const usersFile = (url) => `packages/usecase-bdd/targets/${new URL(url).host.replace(/[^a-z0-9.-]/gi, '_')}.json`;

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1']);
// The same pattern as deployed.ts: a host whose name says production is refused even with a users file.
const PRODUCTION = /(^|[-.])(prod|production|prd|live)([-.]|$)/i;

/** The staging app's console URL from deploy/fly/stg_env.sh, or undefined when this machine names none. */
export function stagingUrl(root) {
  const app = spawnSync('bash', ['-c', '. deploy/fly/stg_env.sh >/dev/null && printf %s "$STG_APP"'], { cwd: root, encoding: 'utf8' });
  return app.status === 0 && app.stdout ? `https://${app.stdout}.fly.dev` : undefined;
}

export function classify(url, { stagingUrl, hasUsersFile }) {
  const u = new URL(url);
  if (LOCAL_HOSTS.has(u.hostname) && !u.username && !u.password) return { kind: 'local' };
  if (stagingUrl && u.origin === new URL(stagingUrl).origin && !u.username && !u.password) return { kind: 'staging' };
  const file = usersFile(url);
  if (hasUsersFile(file)) {
    if (u.protocol !== 'https:') return { refuse: `${url} is not an https origin; a users-file host needs https` };
    if (u.username || u.password || u.port || u.pathname.replace(/\//g, '') || u.search || u.hash) {
      return { refuse: `${url} is more than an origin (user, port, path or query)` };
    }
    if (PRODUCTION.test(u.hostname)) return { refuse: `${u.hostname} looks like production; use cases do not run there` };
    return { kind: 'users', usersFile: file };
  }
  return {
    refuse: `${u.origin} is not a known target. Add ${file} naming each person's account there `
      + '({"people": {"James": {"email": ..., "team": ..., "passwordEnv": "UC_PASSWORD_JAMES"}, ...}}), then run again.',
  };
}

/** The URL's kind, checked against the kind a caller claims (UC_TARGET; empty takes the URL's own). Throws on a
 * refusal or a mismatch, so a direct Playwright run cannot send staging's accounts to another host. */
export function targetKind(url, claimed, known) {
  const got = classify(url, known);
  if (got.refuse) throw new Error(`${got.refuse} (run it through make uc)`);
  if (claimed && claimed !== got.kind) throw new Error(`${url} is not the ${claimed} target; it is ${got.kind}`);
  return got;
}
