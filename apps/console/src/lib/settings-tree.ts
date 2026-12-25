import type { FlagName } from './types/flags';
import type { NavNeed } from './nav';
import { IconAdjustmentsHorizontal, IconBell, IconBrain, IconChartBar, IconCpu, IconGauge, IconGavel, IconGitPullRequest, IconKey, IconLock, IconLogin, IconServer, IconShieldCheck, IconStack2, IconTag, IconUserCircle, IconUserShield, IconWebhook, IconWorld, type Icon } from '@tabler/icons-react';


/**
 * The settings tree: one home per scope. Pages move here one at a time; an entry whose page has not moved yet points at its current route. Team pages live under /settings/team,
 * workspace pages under /settings/workspace, and Govern pages stay where Govern keeps them.
 */
export type SettingsGroup = 'Workspace' | 'Team' | 'Govern';

/** Storage settings decide where every team's files are kept: files-service reads them under settings.manage. */
export const STORAGE_SETTINGS: NavNeed = { area: 'settings', action: 'manage' };
/** Connections and aliases are an account admin's: models-service refuses them to anyone without settings.manage. */
export const MODELS_MANAGE: NavNeed = { area: 'settings', action: 'manage' };
/** A team's webhooks and its usage and cost are team-admin data, each with its own cell. */
export const WEBHOOKS: NavNeed = { area: 'webhooks', action: 'view' };
export const USAGE: NavNeed = { area: 'usage', action: 'view' };
/** platform-service lists a team's API keys to whoever manages its access. */
export const API_KEYS: NavNeed = { area: 'access', action: 'manage' };
/** platform-service reads the workspace's policies (GET /v1/policies) to whoever holds access.view where they act. */
export const POLICIES_VIEW: NavNeed = { area: 'access', action: 'view' };
/** The team's own settings, as AI Risk's business lines: platform-service writes them under team.manage. */
export const TEAM_MANAGE: NavNeed = { area: 'team', action: 'manage' };
/** The gates belong to the team's reviews: who reads Human Tasks reads them. */
export const GATES_VIEW: NavNeed = { area: 'reviews', action: 'view' };
/** Jobs is offered in Settings to who reads workflow runs; the page itself shows what each service lets the person read. */
export const JOBS_VIEW: NavNeed = { area: 'workflows', action: 'view' };

export interface SettingsEntry {
  id: string;
  title: string;
  href: string;
  icon: Icon;
  description: string;
  group: SettingsGroup;
  /** Entries sharing a section nest under one parent row in the sidebar (Govern > Security). */
  section?: string;
  /** The roles-grid cell the page needs (lib/nav.ts); the sidebar and Find offer it only to who holds it. */
  needs?: NavNeed;
  /** The install flag the page needs; off, the sidebar and Find leave it out and its route answers not found. */
  flag?: FlagName;
}

/**
 * The flag behind the settings pages that still draw sample data (Usage and cost, Notifications, Webhooks, Gate policies,
 * My security): an install sees them only with it on, so no one acts on numbers no service holds.
 */
export const SAMPLE_SETTINGS: FlagName = 'sample_settings';

export const SETTINGS_NAV: SettingsEntry[] = [
  { id: 'workspace-general', title: 'General', href: '/settings/workspace', icon: IconAdjustmentsHorizontal, description: 'The workspace’s name, address and logo', group: 'Workspace' },
  { id: 'storage', title: 'Storage', href: '/settings/workspace/storage', icon: IconServer, description: 'Where files are kept, upload limits, scanning and retention', group: 'Workspace', needs: STORAGE_SETTINGS },
  { id: 'model-connections', title: 'Connections', href: '/settings/workspace/model-providers', icon: IconCpu, description: 'Model providers: where the workspace’s AI models are called, and the key each one signs in with', group: 'Workspace', section: 'Models', needs: MODELS_MANAGE },
  { id: 'model-aliases', title: 'Aliases', href: '/settings/workspace/model-aliases', icon: IconTag, description: 'The names builders pick on an agent, and the model each one calls', group: 'Workspace', section: 'Models', needs: MODELS_MANAGE },
  { id: 'agent-instructions', title: 'Agent instructions', href: '/settings/agent-instructions', icon: IconBrain, description: 'The sections an agent’s brief may hold, their order and their presets', group: 'Workspace' },
  { id: 'usage', title: 'Usage and cost', href: '/settings/workspace/usage', icon: IconChartBar, description: 'Tokens, model cost and tool calls for chargeback', group: 'Workspace', needs: USAGE, flag: SAMPLE_SETTINGS },
  { id: 'team-general', title: 'General', href: '/settings/team', icon: IconAdjustmentsHorizontal, description: 'The team’s name, owner and the agent new chats start on', group: 'Team' },
  { id: 'notifications', title: 'Notifications', href: '/settings/team/notifications', icon: IconBell, description: 'Where approvals, SLA warnings and alerts go', group: 'Team', flag: SAMPLE_SETTINGS },
  { id: 'webhooks', title: 'Webhooks', href: '/settings/team/webhooks', icon: IconWebhook, description: 'Send events to the bank’s other systems', group: 'Team', needs: WEBHOOKS, flag: SAMPLE_SETTINGS },
  { id: 'api-keys', title: 'API keys', href: '/settings/team/api-keys', icon: IconKey, description: 'Keys for systems that start runs or read logs', group: 'Team', needs: API_KEYS },
  { id: 'jobs', title: 'Jobs', href: '/work/jobs', icon: IconStack2, description: 'Background work: what is waiting, running or failed', group: 'Team', needs: JOBS_VIEW },
  { id: 'ai-risk', title: 'AI Risk', href: '/settings/team/risk', icon: IconGauge, description: 'The business lines projects are filed under and the knowledge AI Risk reads', group: 'Team', needs: TEAM_MANAGE, flag: 'risk_area' },
  { id: 'policies', title: 'Workspace policies', href: '/govern/policies', icon: IconShieldCheck, description: 'Who may decide what, and how long things may wait', group: 'Govern', section: 'Policies', needs: POLICIES_VIEW },
  { id: 'approvals', title: 'Approvals', href: '/settings/approvals', icon: IconShieldCheck, description: 'Whether agents ask before they change an app, and who answers', group: 'Govern', section: 'Policies', needs: POLICIES_VIEW },
  { id: 'publish-reviews', title: 'Publish reviews', href: '/settings/policies/publish-reviews', icon: IconGitPullRequest, description: 'Which publishes need a second person’s review', group: 'Govern', section: 'Policies', needs: POLICIES_VIEW },
  { id: 'gates', title: 'Gate policies', href: '/settings/policies/gates', icon: IconGavel, description: 'Who reviews at each gate and how long they have', group: 'Govern', section: 'Policies', needs: GATES_VIEW, flag: SAMPLE_SETTINGS },
  { id: 'sign-in', title: 'Sign-in', href: '/settings/security/sign-in', icon: IconLogin, description: 'Sign-in methods, single sign-on, two-step verification and sessions', group: 'Govern', section: 'Security' },
  { id: 'egress', title: 'Egress', href: '/settings/security/egress', icon: IconWorld, description: 'Hosts and private ranges tool calls may reach', group: 'Govern', section: 'Security' },
];

export const SETTINGS_GROUPS: SettingsGroup[] = ['Workspace', 'Team', 'Govern'];

/** The icon of a section's parent row (Govern > Policies, Govern > Security). */
const SECTION_ICON: Record<string, Icon> = { Policies: IconShieldCheck, Security: IconLock, Models: IconCpu };

/** The person's own settings, kept at the bottom of the settings sidebar. */
export const PERSONAL_SETTINGS: { id: string; label: string; href: string; icon: Icon; flag?: FlagName }[] = [
  { id: 'my-account', label: 'My account', href: '/settings/account', icon: IconUserCircle },
  { id: 'my-security', label: 'My security', href: '/settings/account/security', icon: IconUserShield, flag: SAMPLE_SETTINGS },
  { id: 'my-memory', label: 'My memory', href: '/settings/account/memory', icon: IconBrain },
];

/** True on the routes the settings sidebar replaces the app sidebar for. */
export function inSettings(pathname: string): boolean {
  return pathname === '/settings' || pathname.startsWith('/settings/') || pathname === '/account' || pathname.startsWith('/account/');
}

export interface FoundSetting {
  label: string;
  where: string;
  href: string;
  needs?: NavNeed;
  flag?: FlagName;
}

/** What the Find box searches on the live tree: every page by its name and what it holds. */
export function findInSettings(query: string): FoundSetting[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const all = [
    ...SETTINGS_NAV.map((e) => ({ label: e.title, where: `${e.group} · ${e.description}`, href: e.href, needs: e.needs, flag: e.flag, hay: `${e.title} ${e.description} ${e.group}`.toLowerCase() })),
    ...PERSONAL_SETTINGS.map((e) => ({ label: e.label, where: 'My account', href: e.href, flag: e.flag, hay: `${e.label} my account profile password`.toLowerCase() })),
  ];
  return all.filter((h) => q.split(/\s+/).every((w) => h.hay.includes(w))).slice(0, 12);
}

/** What the settings sidebar draws. */
export interface SidebarItem {
  id: string;
  label: string;
  href: string;
  icon: Icon;
  needs?: NavNeed;
  flag?: FlagName;
  children?: { id: string; label: string; href: string; icon: Icon; needs?: NavNeed; flag?: FlagName }[];
}

export interface SidebarTree {
  home: string;
  groups: { label: string; items: SidebarItem[] }[];
  personal: { id: string; label: string; href: string; icon: Icon; flag?: FlagName }[];
  find: (query: string) => FoundSetting[];
}

function itemsOf(group: SettingsGroup): SidebarItem[] {
  const out: SidebarItem[] = [];
  for (const e of SETTINGS_NAV.filter((x) => x.group === group)) {
    if (!e.section) {
      out.push({ id: e.id, label: e.title, href: e.href, icon: e.icon, needs: e.needs, flag: e.flag });
      continue;
    }
    const parent = out.find((o) => o.id === `section-${e.section}`);
    const child = { id: e.id, label: e.title, href: e.href, icon: e.icon, needs: e.needs, flag: e.flag };
    if (parent) parent.children!.push(child);
    else out.push({ id: `section-${e.section}`, label: e.section, href: e.href, icon: SECTION_ICON[e.section] ?? e.icon, children: [child] });
  }
  return out;
}

export const LIVE_TREE: SidebarTree = {
  home: '/settings',
  groups: SETTINGS_GROUPS.map((g) => ({ label: g, items: itemsOf(g) })),
  personal: PERSONAL_SETTINGS,
  find: findInSettings,
};

/**
 * The page the settings sidebar lights for `pathname`: the longest matching route, so /settings/team lights for General
 * and not for Webhooks beneath it. Matched against every page, offered or not, so a hidden row never hands its light to
 * the parent page above it. A page whose row this person is not offered (a member opening a team admin page, which shows
 * its no-access page) lights the Settings title instead, so the sidebar still shows they are in Settings.
 */
export function litSetting(tree: SidebarTree, pathname: string, offered: SidebarTree['groups']): string | undefined {
  const hrefsOf = (groups: SidebarTree['groups']) =>
    groups.flatMap((g) => g.items.flatMap((i) => [i.href, ...(i.children?.map((c) => c.href) ?? [])]));
  const current = hrefsOf(tree.groups)
    .filter((h) => pathname === h || pathname.startsWith(`${h}/`))
    .sort((a, b) => b.length - a.length)[0];
  if (current === undefined || hrefsOf(offered).includes(current)) return current;
  return tree.home;
}

/**
 * The groups the sidebar draws for a person: each row and child whose `needs` they hold (lib/nav.ts `Allows`) and whose
 * `flag` the install turns on. A section whose every page is hidden is left out, so no heading opens onto nothing.
 */
export function offeredGroups(
  tree: SidebarTree,
  allows: (needs?: NavNeed) => boolean | undefined,
  flagOn: (flag?: FlagName) => boolean = () => true,
): SidebarTree['groups'] {
  const offer = (x: { needs?: NavNeed; flag?: FlagName }) => allows(x.needs) === true && flagOn(x.flag);
  return tree.groups.map((g) => ({
    ...g,
    items: g.items
      .filter(offer)
      .map((i) => ({ ...i, children: i.children?.filter(offer) }))
      .filter((i) => !i.children || i.children.length > 0),
  }));
}
