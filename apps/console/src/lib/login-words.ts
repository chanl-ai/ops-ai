// How a person meets an app's login, in one set of words: the admin's per-app setting, the chat's sign-in card, the
// line a team-login action shows, and what a Human Task waiting for a sign-in offers. The user guide uses the same
// words ("Everyone uses the team's login", "Each person signs in").

/** The two answers tools-service takes for who signs in to an app. */
export type SignInSetting = 'team' | 'person';

/** The value each answer saves: the team's login, or each person's own; the team's login is never a backup. */
export const signInFor = (answer: 'shared' | 'each'): SignInSetting => (answer === 'shared' ? 'team' : 'person');

/** The admin's answer for an app, as the app page, the agent's tools row and the Apps grid say it. */
export const signInChoiceWords = (value: string): string => (value === 'team' ? 'Everyone uses the team’s login' : 'Each person signs in');

/** The chat card's title for an app each person signs in to, when the person has no login of their own yet. */
export const signInTitle = (app: string): string => `Sign in to ${app} to continue`;

interface SignedCall {
  server: string;
  signedIn?: { whose: 'team' | 'person'; login: string; app: string } | null;
}

// Servers that are the platform itself, never named to people (tool-call-card.tsx keeps the same list).
const INTERNAL = new Set(['workflows', 'Workflows', 'ops', 'kernel']);

/**
 * One line under a reply naming the apps the team's login was used for. Calls signed with the person's own login say
 * nothing; they act as the person. The login's own name is left out: an account is named after its app unless an admin
 * renames it, so naming it would repeat the app.
 */
export function teamLoginLines(calls: SignedCall[]): string[] {
  const apps = new Set<string>();
  for (const c of calls) {
    if (c.signedIn?.whose !== 'team') continue;
    apps.add(c.server && !INTERNAL.has(c.server) ? c.server : c.signedIn.app);
  }
  if (apps.size === 0) return [];
  return [`Used the team’s login for ${new Intl.ListFormat('en', { type: 'conjunction' }).format([...apps])}`];
}

/**
 * What a Human Task waiting for someone's sign-in offers. The person it waits for only signs in: choosing between
 * their own login and the team's is the admin's per-app setting, never a question in a task. Someone else allowed to run
 * as the team's login (connections.run) may let the run go on with it.
 */
export function connectWaitActions(w: { mine: boolean; teamLogin: boolean; mayRunAsTeam: boolean }): ('sign_in' | 'run_as_team')[] {
  if (w.mine) return ['sign_in'];
  return w.teamLogin && w.mayRunAsTeam ? ['run_as_team'] : [];
}
