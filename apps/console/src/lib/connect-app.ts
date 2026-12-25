import { type AppGroupId, type AppStateId, appStateFor } from './app-state.ts';

/** A knowledge source an installed app offers, as tools-service lists it for the team (`off` apps among them). */
export interface Offered {
  /** The app's card id, `plugin:<id>`. */
  source: string;
  /** The source's name inside its app. */
  id: string;
  title: string;
  plugin: { id: string; title: string };
  /** The source as its app declares it; `site` marks a website. */
  body?: { site?: unknown } | null;
}
interface Card {
  id: string;
  name: string;
  appState: string;
  appGroup: string;
  mayManage?: boolean | null;
}
interface Kind {
  type: string;
  plugin?: string | null;
  source?: string | null;
  site?: boolean | null;
  needsConnection?: boolean | null;
  connected?: boolean | null;
  canCreate?: boolean | null;
  cannotCreateBecause?: string | null;
}

/** The one thing a row of Connect an app offers: choose it, the step that makes it choosable, or whom to ask. */
export type AppRowAction = 'choose' | 'turn_on' | 'add_auth_config' | 'fix_auth_config' | 'sign_in' | 'ask_admin' | 'none';

export interface AppRow<C extends Card = Card, K extends Kind = Kind> {
  /** `<plugin>/<source>`. */
  key: string;
  title: string;
  /** What the app offers as knowledge, in its own words. */
  offers: string;
  /** Why it cannot be chosen yet; empty when it can. */
  why: string;
  action: AppRowAction;
  site: boolean;
  card: C;
  /** How a source of it is set up; present once the app is on for the team. */
  kind?: K;
}

const WHY: Partial<Record<AppStateId, string>> = {
  off: 'Not turned on for your team yet',
  needs_auth_config: 'Its sign-in has not been set up for this workspace',
  auth_config_broken: 'Its sign-in for this workspace needs fixing',
  needs_sign_in: 'On for your team; no account signed in yet',
  test_failed: 'Signed in, but its last test failed',
  removed: 'No longer installed',
};

/**
 * The rows of Connect an app: one for each knowledge source an app offers, for the apps the search found (`cards`),
 * with the app's state and its one next step. An app whose source can be made now is chosen; otherwise the step comes
 * from the one table of app states (lib/app-state.ts), and a step that is not the person's own becomes Ask an admin,
 * since a source reads through the team's account. A website is listed first, then by name.
 */
export function appRows<C extends Card, K extends Kind>(offered: readonly Offered[], cards: readonly C[], kinds: readonly K[]): AppRow<C, K>[] {
  const rows = offered.flatMap((o): AppRow<C, K>[] => {
    const card = cards.find((c) => c.id === o.source);
    if (!card) return [];
    const kind = kinds.find((k) => k.type === 'tool' && k.plugin === o.plugin.id && k.source === o.id);
    const manages = Boolean(card.mayManage);
    const base = { key: `${o.plugin.id}/${o.id}`, title: card.name || o.plugin.title, offers: o.title, site: Boolean(o.body?.site ?? kind?.site), card, kind };
    if (kind && kind.canCreate !== false && (!kind.needsConnection || kind.connected)) return [{ ...base, action: 'choose', why: '' }];
    if (kind && kind.canCreate === false && kind.cannotCreateBecause && (!kind.needsConnection || kind.connected)) return [{ ...base, action: 'none', why: kind.cannotCreateBecause }];
    const next = appStateFor(card.appState as AppStateId, card.appGroup as AppGroupId, manages).action;
    const action: AppRowAction =
      next === 'turn_on' || next === 'add_auth_config' || next === 'fix_auth_config' || next === 'ask_admin' ? next : next === 'sign_in' || next === 'reconnect' ? (manages ? 'sign_in' : 'ask_admin') : 'none';
    return [{ ...base, action, why: WHY[card.appState as AppStateId] ?? kind?.cannotCreateBecause ?? '' }];
  });
  return rows.sort((a, b) => Number(b.site) - Number(a.site) || a.title.localeCompare(b.title) || a.key.localeCompare(b.key));
}

/**
 * The one line above Create that stands for a review step: the name, how many pages a preview found, when it syncs
 * and who reads it. A pushed source has no schedule and says what it receives.
 */
export function connectSummary(s: { name: string; pushed: boolean; pages: { willFetch: number; found: number } | null; schedule: string }): string {
  if (s.pushed) return `${s.name} · receives items your systems send · no schedule.`;
  const pages = s.pages ? [`${s.pages.willFetch.toLocaleString('en-CA')} of ${s.pages.found.toLocaleString('en-CA')} pages found`] : [];
  return `${[s.name, ...pages, s.schedule].join(' · ')} · read by everyone on the team that uses this base.`;
}
