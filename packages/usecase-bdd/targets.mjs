// Which stack a URL is, and so whose sign-ins a run may use there. Only three kinds are known: this machine (a local
// stack or a branch preview, signed in as the dev seed's people), the staging app (its role accounts), and a host with
// a users file naming its accounts (a box or any other install). Anything else is refused before a sign-in is sent.

/** The users file a host other than this machine and staging needs: each persona's email, team and password variable. */
export const usersFile = (url) => `packages/usecase-bdd/targets/${new URL(url).host.replace(/[^a-z0-9.-]/gi, '_')}.json`;

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1']);

export function classify(url, { stagingUrl, hasUsersFile }) {
  const u = new URL(url);
  if (LOCAL_HOSTS.has(u.hostname)) return { kind: 'local' };
  if (stagingUrl && u.origin === new URL(stagingUrl).origin) return { kind: 'staging' };
  const file = usersFile(url);
  if (hasUsersFile(file)) return { kind: 'users', usersFile: file };
  return {
    refuse: `${u.origin} is not a known target. Add ${file} naming each person's account there `
      + '({"people": {"James": {"email": ..., "team": ..., "passwordEnv": "UC_PASSWORD_JAMES"}, ...}}), then run again.',
  };
}
